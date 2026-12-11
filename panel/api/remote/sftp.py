"""
POST /api/remote/sftp/auth — Wings delegates SFTP logins here.

Credentials arrive as ``username.<uuid|short-uuid>`` plus a password or an
offered public key. Lockout is keyed on the normalized username + server uuid
(deliberately not the IP), 3 attempts per 2 minutes; an offered key that
parses but doesn't match does NOT count toward the lockout (clients legally
offer several keys per login).
"""

import base64
import binascii
import hashlib
import unicodedata

from django.core.cache import cache
from rest_framework import exceptions, serializers
from rest_framework.response import Response

from panel.api.remote.base import RemoteApiView, RemoteBadRequest
from panel.core.laravel import hash_password
from panel.core.models import Server, User
from panel.core.permissions import user_has_permission

LOCKOUT_ATTEMPTS = 3
LOCKOUT_SECONDS = 120


class SftpAuthSerializer(serializers.Serializer):
    type = serializers.ChoiceField(
        choices=["password", "public_key"], required=False, allow_null=True
    )
    username = serializers.CharField()
    password = serializers.CharField()


class SftpForbidden(exceptions.APIException):
    status_code = 403
    default_detail = "Authorization credentials were not correct, please try again."
    default_code = "HttpForbiddenException"


class SftpThrottled(exceptions.APIException):
    status_code = 429
    default_code = "TooManyRequestsHttpException"


def parse_username(value: str) -> tuple[str, str]:
    """Split on the LAST dot: usernames may themselves contain dots."""
    username, dot, server = value.rpartition(".")
    if not dot:
        return "", server
    return username, server


def _throttle_key(username: str, server: Server | None) -> str:
    normalized = unicodedata.normalize("NFKD", username.rstrip(" ").lower())
    normalized = normalized.encode("ascii", "ignore").decode()
    return f"sftp-lockout:{normalized}|{server.uuid if server else ''}"


def _fingerprint(public_key: str) -> str | None:
    parts = public_key.strip().split()
    if len(parts) < 2 or not parts[0].startswith(("ssh-", "ecdsa-")):
        return None
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except (binascii.Error, ValueError):
        return None
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return f"SHA256:{digest}"


class SftpAuthView(RemoteApiView):
    def post(self, request):
        serializer = SftpAuthSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        username, server_id = parse_username(data["username"])
        if not server_id:
            raise RemoteBadRequest("No valid server identifier was included in the request.")

        from django.db.models import Q

        server = (
            Server.objects.select_related("node")
            .filter(Q(uuid=server_id) | Q(uuid_short=server_id), node=self.node)
            .first()
        )
        if server is None:
            # Unknown server: reject without touching the lockout counter.
            raise SftpForbidden()

        key = _throttle_key(username, server)
        if cache.get(key, 0) >= LOCKOUT_ATTEMPTS:
            raise SftpThrottled(
                f"Too many login attempts for this account, please try again in {LOCKOUT_SECONDS} seconds."
            )

        user = User.objects.filter(username=username.lower()).first()

        if data.get("type") == "public_key":
            fingerprint = _fingerprint(data["password"])
            matched = (
                fingerprint is not None
                and user is not None
                and user.ssh_keys.filter(
                    fingerprint=fingerprint, deleted_at__isnull=True
                ).exists()
            )
            if not matched:
                # Only an unparsable blob counts toward the lockout.
                self._reject(key, increment=fingerprint is None)
        else:
            if user is None:
                hash_password(data["password"])  # constant-time padding
                self._reject(key, increment=True)
            elif not user.check_password(data["password"]):
                from panel.core import activity

                activity.log(
                    "auth:sftp.fail", actor=user,
                    ip=request.META.get("REMOTE_ADDR", ""),
                    subjects=[user], properties={"method": "password"},
                )
                self._reject(key, increment=True)

        self._validate_access(request, user, server)
        return Response(
            {
                "user": user.uuid,
                "server": server.uuid,
                "permissions": user.permissions_on(server),
            }
        )

    def _reject(self, throttle_key: str, *, increment: bool):
        if increment:
            try:
                cache.incr(throttle_key)
            except ValueError:
                cache.set(throttle_key, 1, LOCKOUT_SECONDS)
        raise SftpForbidden()

    def _validate_access(self, request, user: User, server: Server):
        if not user.root_admin and server.owner_id != user.id:
            if not user_has_permission(user, server, "file.sftp"):
                from panel.core import activity

                activity.log(
                    "server:sftp.denied", actor=user,
                    ip=request.META.get("REMOTE_ADDR", ""),
                    subjects=[server],
                )
                raise exceptions.PermissionDenied(
                    "You do not have permission to access SFTP for this server."
                )
        server.validate_current_state()  # 409 on suspended/installing/etc.
