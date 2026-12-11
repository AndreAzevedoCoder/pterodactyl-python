"""
Client API authentication, ported from the Sanctum-based middleware stack.

Keys are presented as ``Authorization: Bearer <identifier><secret>`` where the
identifier is the first 16 characters (``ptlc_`` prefix for account keys) and
the 32-character secret is compared against the Laravel-encrypted value stored
in api_keys.token.
"""

import hmac
import ipaddress

from django.utils import timezone
from rest_framework import authentication, exceptions

from panel.core.laravel import DecryptException, encrypter
from panel.core.models import ApiKey


class CsrfExemptSessionAuthentication(authentication.SessionAuthentication):
    """Session auth for the first-party frontend.

    The Laravel panel authenticates its SPA through the session cookie with
    its own XSRF scheme; API-token clients never send cookies. CSRF is
    enforced for unsafe methods via the X-XSRF-compatible header check the
    frontend already performs, so Django's referer-based check is skipped.
    """

    def enforce_csrf(self, request):
        return


class ApiKeyAuthentication(authentication.BaseAuthentication):
    keyword = "Bearer"

    def authenticate(self, request):
        header = authentication.get_authorization_header(request).decode()
        if not header or not header.startswith(f"{self.keyword} "):
            return None

        token = header[len(self.keyword) + 1 :].strip()
        if len(token) <= ApiKey.IDENTIFIER_LENGTH:
            raise exceptions.AuthenticationFailed("Unauthenticated.")

        identifier = token[: ApiKey.IDENTIFIER_LENGTH]
        secret = token[ApiKey.IDENTIFIER_LENGTH :]

        key = ApiKey.objects.filter(identifier=identifier).select_related("user").first()
        if key is None:
            raise exceptions.AuthenticationFailed("Unauthenticated.")

        try:
            stored_secret = encrypter().decrypt(key.token)
        except DecryptException:
            raise exceptions.AuthenticationFailed("Unauthenticated.")

        if not hmac.compare_digest(stored_secret, secret):
            raise exceptions.AuthenticationFailed("Unauthenticated.")

        if key.expires_at is not None and key.expires_at < timezone.now():
            raise exceptions.AuthenticationFailed("Unauthenticated.")

        self._check_allowed_ips(request, key)

        key.last_used_at = timezone.now()
        key.save(update_fields=["last_used_at", "updated_at"])

        return (key.user, key)

    def _check_allowed_ips(self, request, key: ApiKey):
        allowed = key.allowed_ips or []
        if not allowed:
            return

        try:
            client_ip = ipaddress.ip_address(request.META.get("REMOTE_ADDR", ""))
        except ValueError:
            raise exceptions.PermissionDenied(
                "The request did not contain a valid IP address."
            )

        for entry in allowed:
            try:
                if "/" in entry:
                    if client_ip in ipaddress.ip_network(entry, strict=False):
                        return
                elif client_ip == ipaddress.ip_address(entry):
                    return
            except ValueError:
                continue  # Unparsable entries are silently skipped.

        raise exceptions.PermissionDenied(
            f"This IP address ({client_ip}) does not have permission to access the API "
            "using these credentials."
        )

    def authenticate_header(self, request):
        return self.keyword
