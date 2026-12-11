"""
/api/client/servers/{server}/backups — a nested ModelViewSet looked up by
backup uuid, with download/lock/restore actions.
"""

from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from panel.api.client.daemon import daemon_call
from panel.api.client.mixins import ServerScopedMixin
from panel.api.exceptions import DisplayException
from panel.api.pagination import BackupPagination
from panel.api.serializers.servers import BackupSerializer
from panel.core import activity
from panel.core.models import Server
from panel.services import node_jwt
from panel.services.wings import BackupsClient


class BackupViewSet(
    ServerScopedMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = BackupSerializer
    pagination_class = BackupPagination
    lookup_field = "uuid"

    server_permissions = {
        "list": "backup.read",
        "retrieve": "backup.read",
        "create": "backup.create",
        "destroy": "backup.delete",
        "download": "backup.download",
        "lock": "backup.delete",
        "restore": "backup.restore",
    }

    def get_queryset(self):
        return self.server.backups.filter(deleted_at__isnull=True).order_by("-created_at")

    def perform_create(self, serializer):
        server = self.server
        server.validate_current_state()

        if server.backup_limit <= 0:
            raise DisplayException(
                "Backups cannot be created for this server because the backup limit is set to 0."
            )
        if self.get_queryset().count() >= server.backup_limit:
            raise DisplayException(
                f"Cannot create a new backup, this server has reached its limit of "
                f"{server.backup_limit} backups."
            )

        from django.conf import settings

        ignored = serializer.validated_data.pop("ignored", "")
        backup = serializer.save(
            server=server,
            disk=settings.BACKUPS["driver"],
            name=serializer.validated_data.get("name")
            or timezone.now().strftime("Backup at %Y-%m-%d %H:%M:%S"),
            ignored_files=[line for line in ignored.splitlines() if line],
        )
        daemon_call(lambda: BackupsClient(server).create(backup, backup.disk))
        activity.log_request(
            self.request, "server:backup.start",
            subjects=[server, backup], properties={"name": backup.name},
        )

    def perform_destroy(self, backup):
        if backup.is_locked:
            raise DisplayException("Cannot delete a backup that is marked as locked.")

        daemon_call(lambda: BackupsClient(self.server).delete(backup))
        backup.soft_delete()
        activity.log_request(
            self.request, "server:backup.delete",
            subjects=[self.server, backup], properties={"name": backup.name},
        )

    @action(detail=True, methods=["get"])
    def download(self, request, server_id=None, uuid=None):
        backup = self.get_object()
        if backup.disk == "s3":
            from panel.services import s3_backups

            url = s3_backups.presign_download(backup)
        elif backup.disk == "wings":
            token = node_jwt.backup_download_token(self.server, request.user, backup)
            url = f"{self.server.node.connection_address}/download/backup?token={token}"
        else:
            raise DisplayException("The backup requested is not stored on this daemon.")
        activity.log_request(
            request, "server:backup.download",
            subjects=[self.server, backup], properties={"name": backup.name},
        )
        return Response({"url": url})

    @action(detail=True, methods=["post"])
    def lock(self, request, server_id=None, uuid=None):
        backup = self.get_object()
        backup.is_locked = not backup.is_locked
        backup.save(update_fields=["is_locked", "updated_at"])
        event = "server:backup.lock" if backup.is_locked else "server:backup.unlock"
        activity.log_request(
            request, event, subjects=[self.server, backup], properties={"name": backup.name}
        )
        return Response(self.get_serializer(backup).data)

    @action(detail=True, methods=["post"])
    def restore(self, request, server_id=None, uuid=None):
        server = self.server
        server.validate_current_state()
        backup = self.get_object()

        if not backup.is_successful or backup.completed_at is None:
            raise DisplayException(
                "This backup cannot be restored: it has not completed or it failed."
            )

        truncate = bool(request.data.get("truncate", False))
        server.status = Server.STATUS_RESTORING_BACKUP
        server.save(update_fields=["status", "updated_at"])
        daemon_call(lambda: BackupsClient(server).restore(backup, backup.disk, truncate))
        activity.log_request(
            request, "server:backup.restore",
            subjects=[server, backup],
            properties={"name": backup.name, "truncate": truncate},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
