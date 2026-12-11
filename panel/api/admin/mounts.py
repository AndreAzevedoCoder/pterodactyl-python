"""
/api/admin/mounts — mount CRUD with path-safety validation, plus egg/node
attachment. Server mounting lives on the admin servers endpoints.
"""

import posixpath

from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.filters import SearchFilter
from rest_framework.response import Response

from panel.api.admin.mixins import AdminApiMixin
from panel.core import activity
from panel.core.models import Egg, Mount, Node

# /etc/pterodactyl and everything beneath it may never be a source; the
# volumes directories may not be mounted wholesale; the container home may
# not be mounted over.
PROTECTED_SOURCE_TREES = ["/etc/pterodactyl"]
INVALID_SOURCES = ["/etc/pterodactyl", "/var/lib/pterodactyl/volumes", "/srv/daemon-data"]
INVALID_TARGETS = ["/home/container"]


class MountSerializer(serializers.ModelSerializer):
    eggs_count = serializers.IntegerField(source="eggs.count", read_only=True)
    nodes_count = serializers.IntegerField(source="nodes.count", read_only=True)
    servers_count = serializers.IntegerField(source="servers.count", read_only=True)

    class Meta:
        model = Mount
        fields = [
            "id", "uuid", "name", "description", "source", "target",
            "read_only", "user_mountable",
            "eggs_count", "nodes_count", "servers_count",
        ]
        read_only_fields = ["id", "uuid"]
        extra_kwargs = {
            "read_only": {"default": False},
            "user_mountable": {"default": False},
            "description": {"required": False, "allow_null": True, "allow_blank": True},
        }

    def validate_name(self, value):
        if not 2 <= len(value) <= 64:
            raise serializers.ValidationError("The name must be between 2 and 64 characters.")
        queryset = Mount.objects.filter(name=value)
        if self.instance:
            queryset = queryset.exclude(id=self.instance.id)
        if queryset.exists():
            raise serializers.ValidationError("A mount with this name already exists.")
        return value

    def validate_source(self, value):
        path = self._absolute(value, "source")
        for protected in PROTECTED_SOURCE_TREES:
            if path == protected or path.startswith(protected + "/"):
                raise serializers.ValidationError(f"{protected} may not be mounted.")
        if path in INVALID_SOURCES:
            raise serializers.ValidationError(f"{path} may not be mounted.")
        return path

    def validate_target(self, value):
        path = self._absolute(value, "target")
        if path in INVALID_TARGETS:
            raise serializers.ValidationError(f"{path} may not be mounted over.")
        return path

    @staticmethod
    def _absolute(value, field):
        if not value.startswith("/"):
            raise serializers.ValidationError("Must be an absolute path.")
        return posixpath.normpath(value)


class AdminMountViewSet(AdminApiMixin, viewsets.ModelViewSet):
    serializer_class = MountSerializer
    queryset = Mount.objects.order_by("id")
    filter_backends = [SearchFilter]
    search_fields = ["name", "source", "target"]
    http_method_names = ["get", "post", "put", "patch", "delete"]

    def perform_create(self, serializer):
        mount = serializer.save()
        activity.log_request(self.request, "admin:mount.create", properties={"name": mount.name})

    def perform_update(self, serializer):
        mount = serializer.save()
        activity.log_request(self.request, "admin:mount.update", properties={"name": mount.name})

    def perform_destroy(self, mount):
        name = mount.name
        mount.delete()
        activity.log_request(self.request, "admin:mount.delete", properties={"name": name})

    @action(detail=True, methods=["post"])
    def eggs(self, request, pk=None):
        mount = self.get_object()
        ids = self._validated_ids(request, "eggs", Egg)
        mount.eggs.add(*ids)  # additive, never detaching
        activity.log_request(request, "admin:mount.attach-egg", properties={"eggs": ids})
        return Response(self.get_serializer(mount).data)

    @action(detail=True, methods=["post"])
    def nodes(self, request, pk=None):
        mount = self.get_object()
        ids = self._validated_ids(request, "nodes", Node)
        mount.nodes.add(*ids)
        activity.log_request(request, "admin:mount.attach-node", properties={"nodes": ids})
        return Response(self.get_serializer(mount).data)

    @action(detail=True, methods=["delete"], url_path=r"eggs/(?P<egg_id>\d+)")
    def detach_egg(self, request, pk=None, egg_id=None):
        mount = self.get_object()
        if not mount.eggs.filter(id=egg_id).exists():
            raise NotFound()
        mount.eggs.remove(egg_id)
        activity.log_request(request, "admin:mount.detach-egg", properties={"egg": int(egg_id)})
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["delete"], url_path=r"nodes/(?P<node_id>\d+)")
    def detach_node(self, request, pk=None, node_id=None):
        mount = self.get_object()
        if not mount.nodes.filter(id=node_id).exists():
            raise NotFound()
        mount.nodes.remove(node_id)
        activity.log_request(request, "admin:mount.detach-node", properties={"node": int(node_id)})
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _validated_ids(self, request, field, model) -> list[int]:
        values = request.data.get(field)
        if not isinstance(values, list) or not values:
            raise serializers.ValidationError({field: ["A non-empty id list is required."]})
        try:
            ids = [int(value) for value in values]
        except (TypeError, ValueError):
            raise serializers.ValidationError({field: ["Ids must be integers."]})
        found = set(model.objects.filter(id__in=ids).values_list("id", flat=True))
        missing = [i for i in ids if i not in found]
        if missing:
            raise serializers.ValidationError(
                {f"{field}.{ids.index(missing[0])}": ["The selected id is invalid."]}
            )
        return ids
