"""
The server resource: list/retrieve plus the RPC-style actions that operate on
a single server (power, commands, websocket credentials, live resources,
console logs, settings, and startup variables).
"""

from django.db.models import Q
from django.utils.functional import cached_property
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.filters import SearchFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from panel.api.client.daemon import daemon_call
from panel.api.client.mixins import ClientApiMixin, resolve_server
from panel.api.exceptions import DisplayException
from panel.api.permissions import ClientApiKeyAllowed, HasServerPermission
from panel.api.serializers.servers import (
    EggVariableSerializer,
    ServerDetailSerializer,
    ServerSerializer,
    StatsSerializer,
)
from panel.core import activity
from panel.core.models import Node, Server, ServerVariable
from panel.core.permissions import PERMISSIONS, user_has_permission
from panel.services import node_jwt
from panel.services.wings import ServerClient

POWER_PERMISSIONS = {
    "start": "control.start",
    "stop": "control.stop",
    "restart": "control.restart",
    "kill": "control.stop",
}


class PowerSerializer(serializers.Serializer):
    signal = serializers.ChoiceField(choices=sorted(POWER_PERMISSIONS))


class CommandSerializer(serializers.Serializer):
    command = serializers.CharField()


class RenameSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=191)
    description = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )


class DockerImageSerializer(serializers.Serializer):
    docker_image = serializers.CharField()


class StartupVariableSerializer(serializers.Serializer):
    key = serializers.CharField()
    value = serializers.CharField(allow_blank=True, allow_null=True, default="")


class PermissionCatalogView(ClientApiMixin, APIView):
    """The subuser permission catalog the frontend renders."""

    def get(self, request):
        return Response({"permissions": PERMISSIONS})


class ServerViewSet(ClientApiMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class = ServerSerializer
    permission_classes = [IsAuthenticated, ClientApiKeyAllowed, HasServerPermission]
    filter_backends = [SearchFilter]
    search_fields = ["name", "uuid", "uuid_short", "external_id", "description"]

    server_permissions = {
        "command": "control.console",
        "websocket": "websocket.connect",
        "logs": "websocket.connect",
        "rename": "settings.rename",
        "reinstall": "settings.reinstall",
        "docker_image": "startup.docker-image",
        "startup": "startup.read",
        "startup_variable": "startup.update",
    }

    def get_serializer_class(self):
        if self.action == "retrieve":
            return ServerDetailSerializer
        return ServerSerializer

    def get_required_server_permission(self):
        return self.server_permissions.get(self.action)

    @cached_property
    def server(self) -> Server:
        return resolve_server(self.request, self.kwargs["pk"])

    def get_object(self) -> Server:
        return self.server

    def get_queryset(self):
        user = self.request.user
        list_type = self.request.query_params.get("type")
        if list_type not in (None, "", "owner", "admin", "admin-all"):
            raise ValidationError({"type": "The selected type is invalid."})

        if list_type == "admin":
            queryset = (
                Server.objects.exclude(Q(owner=user) | Q(subusers__user=user))
                if user.root_admin
                else Server.objects.none()
            )
        elif list_type == "admin-all":
            queryset = Server.objects.all() if user.root_admin else Server.objects.none()
        elif list_type == "owner":
            queryset = Server.objects.filter(owner=user)
        else:
            queryset = user.accessible_servers()

        return queryset.select_related("node", "egg", "allocation").order_by("id")

    # -- RPC actions ---------------------------------------------------------

    @action(detail=True, methods=["post"])
    def power(self, request, pk=None):
        serializer = PowerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        signal = serializer.validated_data["signal"]

        if not user_has_permission(request.user, self.server, POWER_PERMISSIONS[signal]):
            raise PermissionDenied()
        self.server.validate_current_state()

        daemon_call(lambda: ServerClient(self.server).power(signal))
        activity.log_request(request, f"server:power.{signal}", subjects=[self.server])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"])
    def command(self, request, pk=None):
        serializer = CommandSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.server.validate_current_state()

        command = serializer.validated_data["command"]
        daemon_call(lambda: ServerClient(self.server).send_commands([command]))
        activity.log_request(
            request, "server:console.command",
            subjects=[self.server], properties={"command": command},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"])
    def websocket(self, request, pk=None):
        server = self.server
        permissions = request.user.permissions_on(server)
        node = server.node
        transfer = server.active_transfer
        if transfer is not None:
            if "admin.websocket.transfer" not in permissions:
                raise PermissionDenied()
            if transfer.archived:
                node = Node.objects.get(id=transfer.new_node)

        token = node_jwt.websocket_token(node, server, request.user, permissions)
        socket = node.connection_address.replace("https://", "wss://").replace(
            "http://", "ws://"
        )
        return Response(
            {"token": token, "socket": f"{socket}/api/servers/{server.uuid}/ws"}
        )

    @action(detail=True, methods=["get"])
    def resources(self, request, pk=None):
        from django.core.cache import cache

        key = f"server-resources:{self.server.uuid}"
        payload = cache.get(key)
        if payload is None:
            payload = daemon_call(lambda: ServerClient(self.server).details())
            cache.set(key, payload, 20)
        return Response(StatsSerializer.from_daemon(payload))

    @action(detail=True, methods=["get"])
    def logs(self, request, pk=None):
        try:
            lines = min(int(request.query_params.get("lines", 100)), 100)
        except (TypeError, ValueError):
            lines = 100
        data = daemon_call(lambda: ServerClient(self.server).logs(lines))
        return Response({"lines": data})

    @action(detail=True, methods=["post"], url_path="settings/rename")
    def rename(self, request, pk=None):
        serializer = RenameSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        server = self.server
        properties = {"old": server.name, "new": serializer.validated_data["name"]}
        server.name = serializer.validated_data["name"]
        if "description" in serializer.validated_data:
            server.description = serializer.validated_data["description"] or ""
        server.save()
        activity.log_request(
            request, "server:settings.rename", subjects=[server], properties=properties
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="settings/reinstall")
    def reinstall(self, request, pk=None):
        server = self.server
        server.validate_current_state()
        server.status = Server.STATUS_INSTALLING
        server.save(update_fields=["status", "updated_at"])
        daemon_call(lambda: ServerClient(server).reinstall())
        activity.log_request(request, "server:settings.reinstall", subjects=[server])
        return Response(status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=["put"], url_path="settings/docker-image")
    def docker_image(self, request, pk=None):
        serializer = DockerImageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        image = serializer.validated_data["docker_image"]

        server = self.server
        server.validate_current_state()
        if image not in (server.egg.docker_images or {}).values():
            raise DisplayException(
                "This Docker image is not allowed for the egg assigned to this server."
            )

        old = server.image
        server.image = image
        server.save(update_fields=["image", "updated_at"])
        activity.log_request(
            request, "server:startup.image",
            subjects=[server], properties={"old": old, "new": image},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"])
    def startup(self, request, pk=None):
        server = self.server
        variables = [v for v in server.resolved_variables() if v.user_viewable]
        return Response(
            {
                "variables": EggVariableSerializer(variables, many=True).data,
                "startup_command": server.startup_command(),
                "raw_startup_command": server.startup,
                "docker_images": server.egg.docker_images or {},
            }
        )

    @action(detail=True, methods=["put"], url_path="startup/variable")
    def startup_variable(self, request, pk=None):
        serializer = StartupVariableSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        key = serializer.validated_data["key"]
        value = serializer.validated_data["value"] or ""

        server = self.server
        variable = server.egg.variables.filter(env_variable=key).first()
        if variable is None or not variable.user_viewable:
            raise NotFound("The environment variable you are trying to edit does not exist.")
        if not variable.user_editable:
            raise DisplayException("The environment variable you are trying to edit is read-only.")

        ServerVariable.objects.update_or_create(
            server=server, variable=variable, defaults={"variable_value": str(value)}
        )
        activity.log_request(
            request, "server:startup.edit",
            subjects=[server],
            properties={"variable": variable.env_variable, "new": str(value)},
        )

        resolved = next(v for v in server.resolved_variables() if v.id == variable.id)
        return Response(
            {
                "variable": EggVariableSerializer(resolved).data,
                "startup_command": server.startup_command(),
                "raw_startup_command": server.startup,
            }
        )
