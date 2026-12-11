"""
/api/admin/eggs — full egg management: CRUD, variables (with reordering and
rule validation), install scripts, PTDL import/export, and tag assignment.
"""

import json
import re

from django.db import transaction
from django.http import HttpResponse
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.filters import SearchFilter
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from panel.api.admin.mixins import AdminApiMixin
from panel.api.application.serializers import AdminEggSerializer, AdminEggVariableSerializer
from panel.api.exceptions import DisplayException
from panel.core import activity
from panel.core.models import Egg, EggVariable
from panel.services import egg_sharing
from panel.services.egg_sharing import RESERVED_ENV_NAMES

DOCKER_IMAGE_LINE = re.compile(r"^[\w#\.\/\- ]*\|?~?[\w\.\/\-:@ ]*$")
ENV_VARIABLE = re.compile(r"^[\w]{1,191}$")


def _normalize_docker_images(value) -> dict:
    """Accept either the {label: image} object or the legacy newline-separated
    "Label|image" string the PHP admin UI submits."""
    if isinstance(value, dict) and value:
        return {str(k): str(v) for k, v in value.items()}
    if isinstance(value, str):
        images = {}
        for line in value.splitlines():
            line = line.strip()
            if not line:
                continue
            if not DOCKER_IMAGE_LINE.match(line):
                raise serializers.ValidationError(
                    {"docker_images": [f'"{line[:64]}" is not a valid Docker image.']}
                )
            label, _, image = line.partition("|")
            images[label.strip()] = (image or label).strip()
        if images:
            return images
    raise serializers.ValidationError(
        {"docker_images": ["At least one Docker image is required."]}
    )


def _validate_json_field(field, value):
    if value in (None, ""):
        return None
    try:
        json.loads(value)
    except ValueError:
        raise serializers.ValidationError({field: ["Must be a valid JSON string."]})
    return value


class EggWriteSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=191)
    description = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    docker_images = serializers.JSONField()
    force_outgoing_ip = serializers.BooleanField(default=False)
    file_denylist = serializers.ListField(child=serializers.CharField(), required=False)
    features = serializers.ListField(child=serializers.CharField(), required=False)
    startup = serializers.CharField()
    config_from = serializers.IntegerField(required=False, allow_null=True)
    config_stop = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=191
    )
    config_startup = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    config_logs = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    config_files = serializers.CharField(required=False, allow_null=True, allow_blank=True)

    def validate_docker_images(self, value):
        return _normalize_docker_images(value)

    def validate_config_from(self, value):
        if not value:  # the legacy 0 sentinel means "no parent"
            return None
        if not Egg.objects.filter(id=value).exists():
            raise serializers.ValidationError("The selected parent egg does not exist.")
        return value

    def validate(self, attrs):
        for field in ("config_startup", "config_logs", "config_files"):
            if field in attrs:
                attrs[field] = _validate_json_field(field, attrs[field])
        if attrs.get("config_stop") == "":
            attrs["config_stop"] = None
        if attrs.get("description") == "":
            attrs["description"] = None
        return attrs


class AdminEggViewSet(AdminApiMixin, viewsets.ModelViewSet):
    serializer_class = AdminEggSerializer
    filter_backends = [SearchFilter]
    search_fields = ["name", "author", "uuid"]
    http_method_names = ["get", "post", "put", "patch", "delete"]

    def get_queryset(self):
        return Egg.objects.prefetch_related("variables").order_by("id")

    def create(self, request):
        serializer = EggWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        config_from = data.pop("config_from", None)

        egg = Egg.objects.create(
            author=request.user.email, config_from_id=config_from, **data
        )
        activity.log_request(request, "admin:egg.create", properties={"name": egg.name})
        return Response(
            AdminEggSerializer(egg).data, status=status.HTTP_201_CREATED
        )

    def update(self, request, pk=None, partial=False):
        egg = self.get_object()
        serializer = EggWriteSerializer(data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if "config_from" in data:
            egg.config_from_id = data.pop("config_from")
        for field, value in data.items():
            setattr(egg, field, value)
        egg.save()
        activity.log_request(request, "admin:egg.update", properties={"name": egg.name})
        return Response(AdminEggSerializer(egg).data)

    def perform_destroy(self, egg):
        if egg.servers.exists():
            raise DisplayException("Cannot delete an egg that has servers assigned to it.")
        if egg.config_children.exists():
            raise DisplayException(
                "Cannot delete an egg that other eggs inherit configuration from."
            )
        from panel.core.models import Taggable

        name = egg.name
        with transaction.atomic():
            Taggable.objects.filter(taggable_type="egg", taggable_id=egg.id).delete()
            egg.delete()
        activity.log_request(self.request, "admin:egg.delete", properties={"name": name})

    # -- Install scripts -------------------------------------------------------

    @action(detail=True, methods=["get", "put"])
    def scripts(self, request, pk=None):
        egg = self.get_object()
        if request.method == "GET":
            return Response(
                {
                    "script_install": egg.script_install,
                    "script_is_privileged": egg.script_is_privileged,
                    "script_entry": egg.script_entry,
                    "script_container": egg.script_container,
                    "copy_script_from": egg.copy_script_from_id,
                }
            )

        class ScriptSerializer(serializers.Serializer):
            script_install = serializers.CharField(
                required=False, allow_null=True, allow_blank=True
            )
            script_is_privileged = serializers.BooleanField(required=False)
            script_entry = serializers.CharField(required=False)
            script_container = serializers.CharField(required=False)
            copy_script_from = serializers.IntegerField(required=False, allow_null=True)

        serializer = ScriptSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if "copy_script_from" in data:
            source = data.pop("copy_script_from") or None
            if source is not None and not Egg.objects.filter(id=source).exists():
                raise DisplayException("The egg to copy a script from does not exist.")
            egg.copy_script_from_id = source
        if data.get("script_install") == "":
            data["script_install"] = None
        for field, value in data.items():
            setattr(egg, field, value)
        egg.save()
        activity.log_request(request, "admin:egg.scripts", properties={"name": egg.name})
        return Response(AdminEggSerializer(egg).data)

    # -- Export / import -------------------------------------------------------

    @action(detail=True, methods=["get"])
    def export(self, request, pk=None):
        egg = self.get_object()
        body = json.dumps(egg_sharing.export_egg(egg), indent=4)
        slug = re.sub(r"[^\w]+", "-", egg.name.lower()).strip("-")
        response = HttpResponse(body, content_type="application/json")
        response["Content-Disposition"] = f"attachment; filename=egg-{slug}.json"
        return response

    @action(detail=True, methods=["post"], url_path="import")
    def import_update(self, request, pk=None):
        egg = self.get_object()
        parsed = egg_sharing.parse_egg_file(_read_import_payload(request))
        egg = egg_sharing.update_egg_from_import(egg, parsed)
        activity.log_request(
            request, "admin:egg.update-import", properties={"name": egg.name}
        )
        return Response(AdminEggSerializer(egg).data)

    # -- Tags -------------------------------------------------------------------

    @action(detail=True, methods=["put"])
    def tags(self, request, pk=None):
        from panel.api.admin.tags import sync_tags

        egg = self.get_object()
        slugs = sync_tags(
            taggable_type="egg", taggable_id=egg.id, kind="egg",
            values=request.data.get("tags"),
        )
        activity.log_request(request, "admin:egg.tags", properties={"tags": slugs})
        return Response({"tags": slugs})

    # -- Variables ---------------------------------------------------------------

    @action(detail=True, methods=["get", "post"])
    def variables(self, request, pk=None):
        egg = self.get_object()
        if request.method == "GET":
            return Response(
                AdminEggVariableSerializer(_ordered_variables(egg), many=True).data
            )

        serializer = EggVariableWriteSerializer(
            data=request.data, context={"egg": egg}
        )
        serializer.is_valid(raise_exception=True)
        variable = EggVariable.objects.create(egg=egg, **serializer.validated_data)
        activity.log_request(
            request, "admin:egg-variable.create", properties={"name": variable.name}
        )
        return Response(
            AdminEggVariableSerializer(variable).data, status=status.HTTP_201_CREATED
        )


def _ordered_variables(egg):
    """NULL sort orders last, then by sort order, then by id."""
    from django.db.models import F

    return egg.variables.order_by(F("sort_order").asc(nulls_last=True), "id")


class EggVariableWriteSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=191)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    env_variable = serializers.RegexField(r"^[\w]{1,191}$")
    rules = serializers.CharField()
    default_value = serializers.CharField(allow_blank=True)
    user_viewable = serializers.BooleanField(default=False)
    user_editable = serializers.BooleanField(default=False)

    def validate_env_variable(self, value):
        if value.upper() in RESERVED_ENV_NAMES:
            raise serializers.ValidationError(
                f"{value} is reserved: Wings provides it automatically."
            )
        egg = self.context["egg"]
        queryset = egg.variables.filter(env_variable=value)
        current = self.context.get("variable")
        if current is not None:
            queryset = queryset.exclude(id=current.id)
        if queryset.exists():
            raise serializers.ValidationError(
                "A variable with that environment name already exists on this egg."
            )
        return value

    def validate(self, attrs):
        # The rule string must at least be parseable by the evaluator the
        # panel uses when clients edit startup variables.
        from panel.services import egg_rules

        try:
            egg_rules.validate_value("test", attrs.get("rules"))
        except serializers.ValidationError:
            pass  # "test" failing the rules is fine; a parse crash is not
        return attrs


class EggVariableDetailView(AdminApiMixin, APIView):
    def _get(self, egg_id, variable_id):
        variable = EggVariable.objects.filter(egg_id=egg_id, id=variable_id).first()
        if variable is None:
            raise NotFound()
        return variable

    def put(self, request, egg_id, variable_id):
        variable = self._get(egg_id, variable_id)
        serializer = EggVariableWriteSerializer(
            data=request.data, context={"egg": variable.egg, "variable": variable}
        )
        serializer.is_valid(raise_exception=True)
        for field, value in serializer.validated_data.items():
            setattr(variable, field, value)
        variable.save()
        activity.log_request(
            request, "admin:egg-variable.update", properties={"name": variable.name}
        )
        return Response(AdminEggVariableSerializer(variable).data)

    def delete(self, request, egg_id, variable_id):
        variable = self._get(egg_id, variable_id)
        name = variable.name
        variable.delete()
        activity.log_request(
            request, "admin:egg-variable.delete", properties={"name": name}
        )
        return Response(status=204)


class EggVariableReorderView(AdminApiMixin, APIView):
    def put(self, request, egg_id):
        egg = Egg.objects.filter(id=egg_id).first()
        if egg is None:
            raise NotFound()

        order = request.data.get("order")
        if not isinstance(order, list) or not order:
            raise serializers.ValidationError({"order": ["An ordered id list is required."]})

        with transaction.atomic():
            for index, variable_id in enumerate(order):
                egg.variables.filter(id=variable_id).update(sort_order=index)
        activity.log_request(
            request, "admin:egg-variable.reorder", properties={"egg": egg.name}
        )
        return Response(
            AdminEggVariableSerializer(_ordered_variables(egg), many=True).data
        )


def _read_import_payload(request):
    """Accept the definition as an uploaded file or as the raw JSON body."""
    upload = request.FILES.get("import_file")
    if upload is not None:
        if upload.size > 1000 * 1024:
            raise serializers.ValidationError(
                {"import_file": ["The egg file may not be larger than 1000 KB."]}
            )
        try:
            return json.load(upload)
        except ValueError:
            raise serializers.ValidationError(
                {"import_file": ["The uploaded file is not valid JSON."]}
            )
    if isinstance(request.data, dict) and request.data:
        return request.data
    raise serializers.ValidationError({"import_file": ["An egg file is required."]})


class EggImportView(AdminApiMixin, APIView):
    parser_classes = [MultiPartParser, JSONParser]

    def post(self, request):
        parsed = egg_sharing.parse_egg_file(_read_import_payload(request))
        egg = egg_sharing.import_egg(parsed)
        activity.log_request(request, "admin:egg.import", properties={"name": egg.name})
        return Response(AdminEggSerializer(egg).data, status=status.HTTP_201_CREATED)
