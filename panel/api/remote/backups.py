"""
/api/remote/backups/{uuid}: S3 multipart presigning, completion reporting,
and restore status callbacks.
"""

from django.db import transaction
from django.utils import timezone
from rest_framework import exceptions, serializers
from rest_framework.response import Response

from panel.api.remote.base import (
    RemoteApiView,
    RemoteBadRequest,
    RemoteConflict,
    RemoteForbidden,
    no_content,
)
from panel.core import activity
from panel.core.models import Backup


def _get_backup(view, uuid: str) -> Backup:
    backup = Backup.objects.select_related("server__node").filter(uuid=uuid).first()
    if backup is None:
        raise exceptions.NotFound()
    if backup.server.node_id != view.node.id:
        raise RemoteForbidden()
    return backup


class BackupView(RemoteApiView):
    """GET presigns S3 multipart URLs; POST reports completion.

    S3-backed backups are not configured in this port yet; the default `wings`
    adapter answers GET exactly like the PHP panel does without S3: HTTP 400.
    """

    def get(self, request, uuid):
        try:
            size = int(request.query_params.get("size", 0))
        except (TypeError, ValueError):
            size = 0
        if size <= 0:
            raise RemoteBadRequest('A non-empty "size" query parameter must be provided.')

        backup = _get_backup(self, uuid)
        if backup.completed_at is not None:
            raise RemoteConflict("This backup is already in a completed state.")

        from panel.services import s3_backups

        if not s3_backups.enabled():
            raise RemoteBadRequest(
                "The configured backup adapter is not an S3 compatible adapter."
            )
        return Response(s3_backups.presign_upload(backup, size))

    def post(self, request, uuid):
        backup = _get_backup(self, uuid)
        if backup.is_successful:
            raise RemoteBadRequest(
                "Cannot update the status of a backup that is already marked as completed."
            )

        serializer = CompleteBackupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        successful = data["successful"]

        with transaction.atomic():
            backup.is_successful = successful
            backup.is_locked = successful and backup.is_locked  # failed → force-unlock
            backup.checksum = (
                f"{data['checksum_type']}:{data['checksum']}" if successful else None
            )
            backup.bytes = (data.get("size") or 0) if successful else 0
            backup.completed_at = timezone.now()  # even on failure
            backup.save(
                update_fields=[
                    "is_successful", "is_locked", "checksum",
                    "bytes", "completed_at", "updated_at",
                ]
            )

        if backup.disk == "s3":
            from panel.services import s3_backups

            s3_backups.complete_upload(backup, successful, data.get("parts"))

        activity.log(
            "server:backup.complete" if successful else "server:backup.fail",
            ip="127.0.0.1",
            subjects=[backup.server, backup],
            properties={"name": backup.name},
        )
        return no_content()


class CompleteBackupSerializer(serializers.Serializer):
    successful = serializers.BooleanField()
    checksum = serializers.CharField(required=False, allow_null=True)
    checksum_type = serializers.CharField(required=False, allow_null=True)
    size = serializers.IntegerField(required=False, allow_null=True)
    parts = serializers.ListField(child=serializers.DictField(), required=False, allow_null=True)

    def validate(self, attrs):
        if attrs["successful"]:
            errors = {}
            for field in ("checksum", "checksum_type", "size"):
                if attrs.get(field) in (None, ""):
                    errors[field] = [
                        f"The {field} field is required when successful is true."
                    ]
            if errors:
                raise serializers.ValidationError(errors)
        for index, part in enumerate(attrs.get("parts") or []):
            if "etag" not in part or "part_number" not in part:
                raise serializers.ValidationError(
                    {f"parts.{index}.part_number": ["Each part needs etag and part_number."]}
                )
        return attrs


class BackupRestoreView(RemoteApiView):
    def post(self, request, uuid):
        backup = _get_backup(self, uuid)

        successful = request.data.get("successful") if isinstance(request.data, dict) else None
        if not isinstance(successful, bool):
            raise serializers.ValidationError(
                {"successful": ["The successful field is required and must be a boolean."]}
            )

        # Whatever happened, the server is no longer restoring.
        backup.server.status = None
        backup.server.save(update_fields=["status", "updated_at"])

        activity.log(
            "server:backup.restore-complete" if successful else "server:backup.restore-failed",
            ip="127.0.0.1",
            subjects=[backup.server, backup],
            properties={"name": backup.name},
        )
        return no_content()
