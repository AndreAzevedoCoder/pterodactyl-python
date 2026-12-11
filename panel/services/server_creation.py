"""
Server provisioning, ported from the CreateServer action: allocation selection
(explicit or automatic deployment), egg variable validation against the egg's
own rule strings, record creation, and the daemon create call — with a full
force-delete rollback when Wings cannot be reached, so an outage never leaves
an orphaned panel record.
"""

import uuid as uuid_module

from django.db import transaction
from rest_framework import serializers

from panel.api.exceptions import DaemonConnectionApiException
from panel.core.models import Allocation, Egg, Server, ServerVariable
from panel.services import deployment, egg_rules, server_management
from panel.services.wings import DaemonConnectionError, ServerClient


def _unique_uuid() -> tuple[str, str]:
    for _ in range(10):
        full = str(uuid_module.uuid4())
        short = full[:8]
        if not Server.objects.filter(uuid=full).exists() and not Server.objects.filter(
            uuid_short=short
        ).exists():
            return full, short
    raise RuntimeError("Could not generate a unique server UUID.")


def validate_environment(egg: Egg, environment: dict, *, admin: bool = True) -> dict:
    """Validate submitted values against each egg variable's rule string.

    Admins validate every variable; lower levels only the user-editable,
    user-viewable ones. Returns {variable_id: value} with unsubmitted
    variables as None.
    """
    variables = egg.variables.all()
    if not admin:
        variables = variables.filter(user_editable=True, user_viewable=True)

    validated = {}
    for variable in variables:
        value = environment.get(variable.env_variable)
        egg_rules.validate_value(
            value, variable.rules, field=f"environment.{variable.env_variable}"
        )
        validated[variable.id] = value
    return validated


def create_server(data: dict, deploy: dict | None = None,
                  start_on_completion: bool = False) -> Server:
    egg = Egg.objects.prefetch_related("variables").get(id=data["egg_id"])

    if deploy is not None:
        nodes = deployment.viable_nodes(
            data["memory"],
            data["disk"],
            location_ids=deploy.get("locations"),
            egg_tag_slugs=[tag.slug for tag in egg.tags],
            deploy_tags=deploy.get("tags"),
        )
        allocation = deployment.select_allocation(
            nodes,
            ports=deploy.get("port_range"),
            dedicated_ip=bool(deploy.get("dedicated_ip")),
        )
        additional_ids = []
    else:
        allocation = Allocation.objects.filter(
            id=data["allocation_id"], server__isnull=True
        ).first()
        if allocation is None:
            raise serializers.ValidationError(
                {"allocation.default": ["The selected allocation does not exist or is already assigned."]}
            )
        additional_ids = data.get("allocation_additional") or []
        taken = Allocation.objects.filter(
            id__in=additional_ids, node=allocation.node, server__isnull=True
        ).count()
        if taken != len(set(additional_ids)):
            raise serializers.ValidationError(
                {"allocation.additional": ["One or more additional allocations are invalid or already assigned."]}
            )

    validated_variables = validate_environment(egg, data.get("environment") or {})

    with transaction.atomic():
        full_uuid, short_uuid = _unique_uuid()
        server = Server.objects.create(
            uuid=full_uuid,
            uuid_short=short_uuid,
            external_id=data.get("external_id") or None,
            name=data["name"],
            description=data.get("description") or "",
            status=Server.STATUS_INSTALLING,
            skip_scripts=data.get("skip_scripts", False),
            owner_id=data["owner_id"],
            node=allocation.node,
            allocation=allocation,
            egg=egg,
            startup=data["startup"],
            image=data["image"],
            memory=data["memory"],
            swap=data["swap"],
            disk=data["disk"],
            io=data["io"],
            cpu=data["cpu"],
            threads=data.get("threads") or None,
            oom_disabled=data.get("oom_disabled", True),
            database_limit=data.get("database_limit"),
            allocation_limit=data.get("allocation_limit"),
            backup_limit=data.get("backup_limit") or 0,
        )
        Allocation.objects.filter(id__in=[allocation.id, *additional_ids]).update(
            server=server
        )
        ServerVariable.objects.bulk_create(
            [
                ServerVariable(
                    server=server,
                    variable_id=variable_id,
                    variable_value="" if value is None else str(value),
                )
                for variable_id, value in validated_variables.items()
            ]
        )

    try:
        ServerClient(server).create(start_on_completion)
    except DaemonConnectionError as exc:
        # A Wings outage must not leave an orphaned record behind.
        server_management.delete(server, force=True)
        raise DaemonConnectionApiException(status_code=504) from exc

    return server
