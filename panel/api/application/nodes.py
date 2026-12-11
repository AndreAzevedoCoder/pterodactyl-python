"""
/api/application/nodes and their allocations.
"""


from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.response import Response

from panel.api.application.mixins import ApplicationApiMixin
from panel.api.application.serializers import (
    AdminAllocationSerializer,
    AdminNodeSerializer,
)
from panel.api.exceptions import DisplayException
from panel.core.models import Allocation, Node
from panel.services.node_config import node_configuration


class NodeViewSet(ApplicationApiMixin, viewsets.ModelViewSet):
    acl_resource = "nodes"
    # The configuration blob leaks the daemon token; GET or not, it is a write-
    # level capability.
    acl_overrides = {"configuration": 2}
    serializer_class = AdminNodeSerializer
    queryset = Node.objects.select_related("location").order_by("id")
    filter_backends = [SearchFilter]
    search_fields = ["name", "fqdn", "uuid"]
    http_method_names = ["get", "post", "patch", "put", "delete"]

    def perform_destroy(self, node):
        if node.servers.exists():
            raise DisplayException("Cannot delete a node that has servers assigned to it.")
        node.delete()

    @action(detail=True, methods=["get"])
    def configuration(self, request, pk=None):
        """The Wings config.yml for this node, as JSON."""
        return Response(node_configuration(self.get_object()))

    @action(detail=False, methods=["get"])
    def deployable(self, request):
        """Nodes with room for the given memory/disk, optionally restricted by
        locations and deployment tags."""
        from panel.services.deployment import viable_nodes

        try:
            memory = int(request.query_params.get("memory"))
            disk = int(request.query_params.get("disk"))
        except (TypeError, ValueError):
            raise serializers.ValidationError(
                {"memory": ["The memory and disk fields are required integers."]}
            )

        locations = request.query_params.getlist("location_ids[]") or (
            request.query_params.get("location_ids", "").split(",")
            if request.query_params.get("location_ids")
            else []
        )
        tags = request.query_params.getlist("tags[]") or (
            request.query_params.get("tags", "").split(",")
            if request.query_params.get("tags")
            else []
        )
        nodes = viable_nodes(
            memory, disk,
            location_ids=[int(i) for i in locations if str(i).isdigit()] or None,
            deploy_tags=[t for t in tags if t],
        )
        return Response(AdminNodeSerializer(nodes, many=True).data)


class AllocationCreateSerializer(serializers.Serializer):
    ip = serializers.IPAddressField()
    alias = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    ports = serializers.ListField(child=serializers.CharField(), allow_empty=False)

    def validate_ports(self, entries):
        """Each entry is a port ("25565") or an inclusive range ("25565-25570")."""
        ports = []
        for entry in entries:
            start, dash, end = str(entry).partition("-")
            try:
                low = int(start)
                high = int(end) if dash else low
            except ValueError:
                raise serializers.ValidationError(f"{entry!r} is not a valid port or range.")
            if not (1024 <= low <= 65535 and 1024 <= high <= 65535 and low <= high):
                raise serializers.ValidationError(
                    f"{entry!r} must be within 1024-65535 and ranges must be ascending."
                )
            if high - low > 1000:
                raise serializers.ValidationError(
                    f"{entry!r} exceeds the maximum of 1000 ports per range."
                )
            ports.extend(range(low, high + 1))
        return sorted(set(ports))


class NodeAllocationViewSet(
    ApplicationApiMixin,
    mixins.ListModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    acl_resource = "allocations"
    serializer_class = AdminAllocationSerializer

    def get_queryset(self):
        return Allocation.objects.filter(node_id=self.kwargs["node_id"]).order_by(
            "ip", "port"
        )

    def create(self, request, node_id=None):
        node = Node.objects.filter(id=node_id).first()
        if node is None:
            from rest_framework.exceptions import NotFound

            raise NotFound()

        serializer = AllocationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        existing = set(
            Allocation.objects.filter(node=node, ip=data["ip"]).values_list(
                "port", flat=True
            )
        )
        created = Allocation.objects.bulk_create(
            [
                Allocation(
                    node=node,
                    ip=data["ip"],
                    ip_alias=data.get("alias") or None,
                    port=port,
                )
                for port in data["ports"]
                if port not in existing
            ]
        )
        return Response(
            AdminAllocationSerializer(created, many=True).data,
            status=status.HTTP_201_CREATED,
        )

    def perform_destroy(self, allocation):
        if allocation.server_id is not None:
            raise DisplayException(
                "Cannot delete an allocation that is currently assigned to a server."
            )
        allocation.delete()
