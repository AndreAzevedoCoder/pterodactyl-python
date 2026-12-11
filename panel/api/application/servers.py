"""
/api/application/servers — administrative server management: CRUD, build and
startup updates, suspension, and reinstalls.

Daemon-failure policy differs deliberately per operation (matching the PHP
panel): create rolls the whole server back; suspend/unsuspend reverts the
status; reinstall rolls back via its transaction; build updates keep the DB
change and only log; delete tolerates a daemon 404 always and everything in
force mode.
"""

import logging

from django.db import transaction
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from panel.api.application.mixins import ApplicationApiMixin
from panel.api.application.serializers import AdminServerSerializer
from panel.api.exceptions import (
    DaemonConnectionApiException,
    DisplayException,
    ServerStateConflict,
)
from panel.core.models import Allocation, Egg, Server, ServerVariable, User
from panel.services import server_creation, server_management
from panel.services.wings import DaemonConnectionError, ServerClient

logger = logging.getLogger(__name__)

DOCKER_IMAGE_REGEX = r"^~?[\w\.\/\-:@ ]*$"
THREADS_REGEX = r"^[0-9\-,]+$"


class LimitsSerializer(serializers.Serializer):
    memory = serializers.IntegerField(min_value=0)
    swap = serializers.IntegerField(min_value=-1)
    disk = serializers.IntegerField(min_value=0)
    io = serializers.IntegerField(min_value=10, max_value=1000)
    cpu = serializers.IntegerField(min_value=0)
    threads = serializers.RegexField(
        THREADS_REGEX, required=False, allow_null=True, allow_blank=True
    )


class PartialLimitsSerializer(serializers.Serializer):
    """Build updates may change any subset of the limits."""

    memory = serializers.IntegerField(min_value=0, required=False)
    swap = serializers.IntegerField(min_value=-1, required=False)
    disk = serializers.IntegerField(min_value=0, required=False)
    io = serializers.IntegerField(min_value=10, max_value=1000, required=False)
    cpu = serializers.IntegerField(min_value=0, required=False)
    threads = serializers.RegexField(
        THREADS_REGEX, required=False, allow_null=True, allow_blank=True
    )


class FeatureLimitsSerializer(serializers.Serializer):
    databases = serializers.IntegerField(min_value=0, allow_null=True, default=None)
    allocations = serializers.IntegerField(min_value=0, allow_null=True, default=None)
    backups = serializers.IntegerField(min_value=0, allow_null=True, default=None)


class DeploySerializer(serializers.Serializer):
    locations = serializers.ListField(
        child=serializers.IntegerField(min_value=1), default=list
    )
    dedicated_ip = serializers.BooleanField(default=False)
    port_range = serializers.ListField(child=serializers.CharField(), default=list)
    tags = serializers.ListField(child=serializers.CharField(), default=list)


class AllocationBlockSerializer(serializers.Serializer):
    default = serializers.IntegerField()
    additional = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list
    )


class CreateServerSerializer(serializers.Serializer):
    external_id = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=191
    )
    name = serializers.CharField(max_length=191)
    description = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    user = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    egg = serializers.PrimaryKeyRelatedField(queryset=Egg.objects.all())
    docker_image = serializers.RegexField(DOCKER_IMAGE_REGEX, max_length=191)
    startup = serializers.CharField()
    environment = serializers.DictField(default=dict)
    skip_scripts = serializers.BooleanField(default=False)
    oom_disabled = serializers.BooleanField(default=True)
    limits = LimitsSerializer()
    feature_limits = FeatureLimitsSerializer()
    allocation = AllocationBlockSerializer(required=False)
    deploy = DeploySerializer(required=False)
    start_on_completion = serializers.BooleanField(default=False)

    def validate_external_id(self, value):
        if value and Server.objects.filter(external_id=value).exists():
            raise serializers.ValidationError("This external ID is already in use.")
        return value

    def validate(self, attrs):
        # Explicit allocation and automatic deployment are mutually exclusive.
        if "deploy" in attrs:
            attrs.pop("allocation", None)
        elif "allocation" not in attrs:
            raise serializers.ValidationError(
                {"allocation": ["Either allocation.default or a deploy object is required."]}
            )
        return attrs


class AdminServerViewSet(ApplicationApiMixin, viewsets.ModelViewSet):
    acl_resource = "servers"
    serializer_class = AdminServerSerializer
    filter_backends = [SearchFilter]
    search_fields = ["uuid", "uuid_short", "name", "description", "external_id", "image"]
    http_method_names = ["get", "post", "patch", "delete"]

    def get_queryset(self):
        return Server.objects.select_related(
            "node", "egg", "allocation", "owner"
        ).order_by("id")

    @action(detail=False, methods=["get"], url_path=r"external/(?P<external_id>[^/]+)")
    def external(self, request, external_id=None):
        server = get_object_or_404(Server, external_id=external_id)
        return Response(self.get_serializer(server).data)

    def create(self, request):
        serializer = CreateServerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        payload = {
            "external_id": data.get("external_id"),
            "name": data["name"],
            "description": data.get("description"),
            "owner_id": data["user"].id,
            "egg_id": data["egg"].id,
            "image": data["docker_image"],
            "startup": data["startup"],
            "environment": data["environment"],
            "skip_scripts": data["skip_scripts"],
            "oom_disabled": data["oom_disabled"],
            **data["limits"],
            "database_limit": data["feature_limits"]["databases"],
            "allocation_limit": data["feature_limits"]["allocations"],
            "backup_limit": data["feature_limits"]["backups"],
        }
        deploy = data.get("deploy")
        if deploy is None:
            payload["allocation_id"] = data["allocation"]["default"]
            payload["allocation_additional"] = data["allocation"]["additional"]

        server = server_creation.create_server(
            payload, deploy=deploy, start_on_completion=data["start_on_completion"]
        )
        return Response(
            self.get_serializer(server).data, status=status.HTTP_201_CREATED
        )

    # -- Partial updates -------------------------------------------------------

    @action(detail=True, methods=["patch"])
    def details(self, request, pk=None):
        server = self.get_object()

        class DetailsSerializer(serializers.Serializer):
            external_id = serializers.CharField(
                required=False, allow_null=True, allow_blank=True, max_length=191
            )
            name = serializers.CharField(max_length=191)
            user = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
            description = serializers.CharField(
                required=False, allow_null=True, allow_blank=True
            )

        serializer = DetailsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        external_id = data.get("external_id") or None
        if external_id and Server.objects.filter(external_id=external_id).exclude(
            id=server.id
        ).exists():
            raise serializers.ValidationError(
                {"external_id": ["This external ID is already in use."]}
            )

        server.external_id = external_id
        server.name = data["name"]
        server.owner = data["user"]
        server.description = data.get("description") or ""
        server.save()
        return Response(self.get_serializer(server).data)

    @action(detail=True, methods=["patch"])
    def build(self, request, pk=None):
        server = self.get_object()

        class BuildSerializer(serializers.Serializer):
            allocation = serializers.IntegerField(required=False)
            oom_disabled = serializers.BooleanField(required=False)
            limits = PartialLimitsSerializer(required=False)
            feature_limits = FeatureLimitsSerializer(required=False)
            add_allocations = serializers.ListField(
                child=serializers.IntegerField(), required=False, default=list
            )
            remove_allocations = serializers.ListField(
                child=serializers.IntegerField(), required=False, default=list
            )

        serializer = BuildSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        with transaction.atomic():
            for field, value in (data.get("limits") or {}).items():
                setattr(server, field, value or None if field == "threads" else value)
            if "oom_disabled" in data:
                server.oom_disabled = data["oom_disabled"]
            if "feature_limits" in data:
                limits = data["feature_limits"]
                server.database_limit = limits["databases"]
                server.allocation_limit = limits["allocations"]
                server.backup_limit = limits["backups"] or 0

            self._process_allocations(server, data)

            if "allocation" in data and data["allocation"] != server.allocation_id:
                target = server.allocations.filter(id=data["allocation"]).first()
                if target is None:
                    raise DisplayException(
                        "The requested default allocation is not currently assigned to this server."
                    )
                server.allocation = target
            server.save()

        try:
            ServerClient(server).sync()
        except DaemonConnectionError as exc:
            # The committed change stands: Wings re-fetches config on boot.
            logger.warning("Failed to sync server %s after build update: %s", server.uuid, exc)

        server.refresh_from_db()
        return Response(self.get_serializer(server).data)

    def _process_allocations(self, server, data):
        add = data.get("add_allocations") or []
        remove = data.get("remove_allocations") or []
        freshly_added = None

        if add:
            eligible = (
                Allocation.objects.select_for_update()
                .filter(node=server.node, id__in=add, server__isnull=True)
                .order_by("id")
            )
            ids = list(eligible.values_list("id", flat=True))
            if ids:
                Allocation.objects.filter(id__in=ids).update(server=server, notes=None)
                freshly_added = ids[0]

        to_release = set(remove) - set(add)
        if server.allocation_id in to_release:
            if freshly_added is None:
                raise DisplayException(
                    "You are attempting to delete the default allocation for this "
                    "server but there is no fallback allocation to use."
                )
            server.allocation_id = freshly_added
        if to_release:
            Allocation.objects.filter(
                node=server.node, server=server, id__in=to_release
            ).update(server=None, notes=None)
        return freshly_added

    @action(detail=True, methods=["patch"])
    def startup(self, request, pk=None):
        server = self.get_object()

        class StartupSerializer(serializers.Serializer):
            startup = serializers.CharField()
            environment = serializers.DictField(default=dict)
            egg = serializers.PrimaryKeyRelatedField(queryset=Egg.objects.all())
            image = serializers.RegexField(DOCKER_IMAGE_REGEX, max_length=191)
            skip_scripts = serializers.BooleanField(default=False)

        serializer = StartupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        egg = data["egg"]

        with transaction.atomic():
            if egg.id != server.egg_id:
                self._change_egg(server, egg)

            if data["environment"]:
                validated = server_creation.validate_environment(
                    egg, data["environment"]
                )
                for variable_id, value in validated.items():
                    if value is None:
                        continue
                    ServerVariable.objects.update_or_create(
                        server=server,
                        variable_id=variable_id,
                        defaults={"variable_value": str(value)},
                    )

            server.startup = data["startup"]
            server.skip_scripts = data["skip_scripts"]
            server.image = data["image"]
            server.save()

        server.refresh_from_db()
        return Response(self.get_serializer(server).data)

    def _change_egg(self, server, egg):
        """Switch eggs, carrying over variable values that remain valid under
        the new egg's own rules; everything else falls back to defaults."""
        from panel.services import egg_rules

        snapshot = {
            sv.variable.env_variable: sv.variable_value
            for sv in server.server_variables.select_related("variable")
        }
        server.server_variables.all().delete()

        for variable in egg.variables.all():
            value = snapshot.get(variable.env_variable)
            if value is None:
                continue
            try:
                egg_rules.validate_value(value, variable.rules)
            except serializers.ValidationError:
                continue  # incompatible: fall back to the default
            ServerVariable.objects.create(
                server=server, variable=variable, variable_value=value
            )

        server.egg = egg
        if egg.startup:
            server.startup = egg.startup
        images = list((egg.docker_images or {}).values())
        if images:
            server.image = images[0]

    # -- Lifecycle -------------------------------------------------------------

    @action(detail=True, methods=["post"])
    def suspend(self, request, pk=None):
        return self._toggle_suspension(True)

    @action(detail=True, methods=["post"])
    def unsuspend(self, request, pk=None):
        return self._toggle_suspension(False)

    def _toggle_suspension(self, suspending: bool):
        server = self.get_object()
        if server.is_suspended() == suspending:
            return Response(status=204)  # idempotent no-op
        if server.active_transfer is not None:
            raise ServerStateConflict(server)

        previous = server.status
        server.status = Server.STATUS_SUSPENDED if suspending else None
        server.save(update_fields=["status", "updated_at"])
        try:
            ServerClient(server).sync()
        except DaemonConnectionError as exc:
            # Suspension must never drift from Wings: revert and surface.
            server.status = previous
            server.save(update_fields=["status", "updated_at"])
            raise DaemonConnectionApiException(status_code=504) from exc
        return Response(status=204)

    @action(detail=True, methods=["post"])
    def reinstall(self, request, pk=None):
        server = self.get_object()
        if server.skip_scripts and server.status not in (
            Server.STATUS_INSTALLING,
            Server.STATUS_INSTALL_FAILED,
            Server.STATUS_REINSTALL_FAILED,
        ):
            raise DisplayException(
                "This server is configured to skip its install script and cannot be reinstalled."
            )
        try:
            with transaction.atomic():
                server.status = Server.STATUS_INSTALLING
                server.save(update_fields=["status", "updated_at"])
                ServerClient(server).reinstall()
        except DaemonConnectionError as exc:
            raise DaemonConnectionApiException(status_code=504) from exc
        return Response(status=204)

    def destroy(self, request, pk=None, force=None):
        server = self.get_object()
        try:
            server_management.delete(server, force=force == "force")
        except DaemonConnectionError as exc:
            raise DaemonConnectionApiException(status_code=504) from exc
        return Response(status=204)
