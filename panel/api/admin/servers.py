"""
/api/admin/servers extras: transfer initiation and progress, server mounts,
and the admin activity feed. Everything else (CRUD, build/startup, suspension)
already lives on /api/application/servers.
"""

from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from panel.api.admin.mixins import AdminApiMixin
from panel.api.exceptions import DaemonConnectionApiException, DisplayException
from panel.core import activity
from panel.core.models import Mount, Node, Server
from panel.services import transfers
from panel.services.wings import DaemonConnectionError


class ServerScopedView(AdminApiMixin, APIView):
    def get_server(self, server_id) -> Server:
        server = Server.objects.select_related("node", "egg", "allocation").filter(
            id=server_id
        ).first()
        if server is None:
            raise NotFound()
        return server


class TransferView(ServerScopedView):
    def get(self, request, server_id):
        """Progress: the in-flight transfer, or 204 when there is none."""
        server = self.get_server(server_id)
        transfer = server.active_transfer
        if transfer is None:
            return Response(status=status.HTTP_204_NO_CONTENT)
        return Response(
            {
                "id": transfer.id,
                "server_id": transfer.server_id,
                "old_node": transfer.old_node,
                "new_node": transfer.new_node,
                "old_allocation": transfer.old_allocation,
                "new_allocation": transfer.new_allocation,
                "successful": transfer.successful,
                "created_at": transfer.created_at,
            }
        )

    def post(self, request, server_id):
        class Input(serializers.Serializer):
            node_id = serializers.PrimaryKeyRelatedField(queryset=Node.objects.all())
            allocation_id = serializers.IntegerField()
            allocation_additional = serializers.ListField(
                child=serializers.IntegerField(), required=False, default=list
            )

        server = self.get_server(server_id)
        serializer = Input(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            transfers.initiate(
                server,
                data["node_id"],
                data["allocation_id"],
                data["allocation_additional"],
            )
        except DaemonConnectionError as exc:
            raise DaemonConnectionApiException(status_code=504) from exc

        activity.log_request(
            request, "admin:server.transfer",
            subjects=[server],
            properties={"name": server.name, "node_id": data["node_id"].id},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class ServerMountView(ServerScopedView):
    """Mounts available to a server are those attached to both its node and
    its egg; attaching requires the server to be installed."""

    def _require_installed(self, server):
        if not server.is_installed():
            raise DisplayException(
                "Access to this resource is not allowed due to the current installation state."
            )

    def _available(self, server):
        return Mount.objects.filter(nodes=server.node, eggs=server.egg).distinct()

    def get(self, request, server_id):
        server = self.get_server(server_id)
        self._require_installed(server)
        mounted = set(server.mounts.values_list("id", flat=True))
        return Response(
            [
                {
                    "id": mount.id,
                    "name": mount.name,
                    "source": mount.source,
                    "target": mount.target,
                    "read_only": mount.read_only,
                    "mounted": mount.id in mounted,
                }
                for mount in self._available(server)
            ]
        )

    def post(self, request, server_id):
        server = self.get_server(server_id)
        self._require_installed(server)
        mount = self._available(server).filter(id=request.data.get("mount_id")).first()
        if mount is None:
            raise serializers.ValidationError(
                {"mount_id": ["The selected mount is not available to this server."]}
            )
        server.mounts.add(mount)
        activity.log_request(
            request, "admin:server.mount",
            subjects=[server], properties={"mount": mount.name},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    def delete(self, request, server_id, mount_id):
        server = self.get_server(server_id)
        self._require_installed(server)
        if not server.mounts.filter(id=mount_id).exists():
            raise NotFound()
        server.mounts.remove(mount_id)
        activity.log_request(
            request, "admin:server.unmount",
            subjects=[server], properties={"mount": int(mount_id)},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
