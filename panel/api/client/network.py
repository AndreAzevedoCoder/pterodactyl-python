"""
/api/client/servers/{server}/network/allocations.
"""

import random

from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from panel.api.client.mixins import ServerScopedMixin
from panel.api.exceptions import DisplayException
from panel.api.serializers.servers import AllocationSerializer
from panel.core import activity
from panel.core.models import Allocation


class AllocationViewSet(
    ServerScopedMixin,
    mixins.ListModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = AllocationSerializer
    pagination_class = None
    http_method_names = ["get", "post", "patch", "delete"]

    server_permissions = {
        "list": "allocation.read",
        "create": "allocation.create",
        "partial_update": "allocation.update",
        "primary": "allocation.update",
        "destroy": "allocation.delete",
    }

    def get_queryset(self):
        return self.server.allocations.order_by("id")

    def create(self, request, server_id=None):
        server = self.server
        limit = server.allocation_limit or 0
        if limit <= server.allocations.count():
            raise DisplayException(
                "Cannot assign additional allocations to this server: limit has been reached."
            )

        available = list(Allocation.objects.filter(node=server.node, server__isnull=True))
        if not available:
            raise DisplayException(
                "No more allocations are available on the node this server is hosted on."
            )

        allocation = random.choice(available)
        allocation.server = server
        allocation.save(update_fields=["server", "updated_at"])
        activity.log_request(
            request, "server:allocation.create",
            subjects=[server], properties={"allocation": f"{allocation.ip}:{allocation.port}"},
        )
        return Response(
            self.get_serializer(allocation).data, status=status.HTTP_201_CREATED
        )

    def perform_update(self, serializer):
        allocation = serializer.save()
        activity.log_request(
            self.request, "server:allocation.notes",
            subjects=[self.server],
            properties={
                "allocation": f"{allocation.ip}:{allocation.port}",
                "notes": allocation.notes,
            },
        )

    @action(detail=True, methods=["post"])
    def primary(self, request, server_id=None, pk=None):
        allocation = self.get_object()
        server = self.server
        server.allocation = allocation
        server.save(update_fields=["allocation", "updated_at"])
        activity.log_request(
            request, "server:allocation.primary",
            subjects=[server], properties={"allocation": f"{allocation.ip}:{allocation.port}"},
        )
        return Response(self.get_serializer(allocation).data)

    def perform_destroy(self, allocation):
        if allocation.id == self.server.allocation_id:
            raise DisplayException("You cannot delete the primary allocation for this server.")

        allocation.server = None
        allocation.notes = None
        allocation.save(update_fields=["server", "notes", "updated_at"])
        activity.log_request(
            self.request, "server:allocation.delete",
            subjects=[self.server],
            properties={"allocation": f"{allocation.ip}:{allocation.port}"},
        )
