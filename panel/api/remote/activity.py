"""
POST /api/remote/activity — Wings ships batches of server activity (console
commands, SFTP actions, power events) for the panel to store.

Events for servers not on the requesting node, or whose event name does not
start with ``server:``, are silently discarded. Unparsable timestamps never
fail the request: the row is stored at "now" with the raw value preserved in
``original_timestamp``.
"""

import ipaddress
import logging
import re
import uuid as uuid_module
from datetime import datetime, timezone as dt_timezone

from rest_framework import serializers
from rest_framework.response import Response

from panel.api.remote.base import RemoteApiView
from panel.core.models import ActivityLog, ActivityLogSubject, Server, User

logger = logging.getLogger(__name__)

FRACTIONAL_Z = re.compile(r"(\.\d+)Z$")


def _validate_uuid(value: str):
    try:
        uuid_module.UUID(value)
    except (TypeError, ValueError):
        raise serializers.ValidationError("Must be a valid UUID.")
    return value


class ActivityEventSerializer(serializers.Serializer):
    user = serializers.CharField(required=False, allow_null=True)
    server = serializers.CharField(validators=[_validate_uuid])
    event = serializers.CharField()
    # The key must be present even when null.
    metadata = serializers.DictField(allow_null=True)
    ip = serializers.CharField(required=False, allow_null=True)
    timestamp = serializers.CharField()

    def validate_user(self, value):
        if value in (None, ""):
            return None
        return _validate_uuid(value)

    def validate_ip(self, value):
        if value in (None, ""):
            return None
        try:
            ipaddress.ip_address(value)
        except ValueError:
            raise serializers.ValidationError("Must be a valid IP address.")
        return value


class ActivityBatchSerializer(serializers.Serializer):
    data = ActivityEventSerializer(many=True, allow_empty=False)


def _parse_timestamp(raw: str):
    cleaned = FRACTIONAL_Z.sub("Z", raw)
    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_timezone.utc)
        return parsed, None
    except ValueError:
        logger.warning("Could not parse activity timestamp %r", raw)
        from django.utils import timezone

        return timezone.now(), raw


class ActivityView(RemoteApiView):
    def post(self, request):
        serializer = ActivityBatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        events = serializer.validated_data["data"]

        servers = {
            server.uuid: server
            for server in Server.objects.filter(
                node=self.node, uuid__in={event["server"] for event in events}
            )
        }
        user_uuids = {event["user"] for event in events if event.get("user")}
        users = {user.uuid: user for user in User.objects.filter(uuid__in=user_uuids)}

        for event in events:
            server = servers.get(event["server"])
            if server is None or not event["event"].startswith("server:"):
                continue  # not this node's server / not a server event: drop

            timestamp, original = _parse_timestamp(event["timestamp"])
            metadata = event.get("metadata") or {}
            if original is not None:
                metadata = {**metadata, "original_timestamp": original}

            actor = users.get(event.get("user") or "")
            log = ActivityLog.objects.create(
                event=event["event"],
                ip=event.get("ip") or "127.0.0.1",
                properties=metadata,
                timestamp=timestamp,
                actor_type="user" if actor else None,
                actor_id=actor.id if actor else None,
            )
            ActivityLogSubject.objects.create(
                activity_log=log, subject_type="server", subject_id=server.id
            )

        return Response(status=200)
