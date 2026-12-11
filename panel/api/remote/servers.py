"""
/api/remote/servers: configuration listing, single-server details, state
reset, install script delivery and install result reporting, and transfer
completion callbacks.
"""

import logging

from django.core.paginator import Paginator
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response

from panel.api.remote.base import (
    RemoteApiView,
    RemoteConflict,
    RemoteForbidden,
    no_content,
)
from panel.core import activity
from panel.core.models import Allocation, Node, Server
from panel.services.egg_configuration import process_configuration
from panel.services.server_configuration import settings_for_server
from panel.services.wings import DaemonConnectionError, ServerClient

logger = logging.getLogger(__name__)


def _server_payload(server: Server) -> dict:
    return {
        "settings": settings_for_server(server),
        "process_configuration": process_configuration(server),
    }


class ServerListView(RemoteApiView):
    """Paginated configurations for every server on the requesting node, in
    the Laravel paginator envelope Wings parses (meta.per_page MUST be an int
    or Wings panics)."""

    def get(self, request):
        try:
            per_page = int(request.query_params.get("per_page", 50))
        except (TypeError, ValueError):
            per_page = 50
        try:
            page_number = max(1, int(request.query_params.get("page", 1)))
        except (TypeError, ValueError):
            page_number = 1

        queryset = (
            Server.objects.filter(node=self.node)
            .select_related("egg__config_from", "allocation", "node__location")
            .prefetch_related("allocations", "server_variables", "egg__variables", "mounts")
            .order_by("id")
        )
        paginator = Paginator(queryset, max(1, per_page))
        page = paginator.get_page(page_number)

        base = request.build_absolute_uri(request.path)

        def page_url(number):
            return f"{base}?page={number}"

        return Response(
            {
                "data": [
                    {"uuid": server.uuid, **_server_payload(server)}
                    for server in page.object_list
                ],
                "links": {
                    "first": page_url(1),
                    "last": page_url(paginator.num_pages),
                    "prev": page_url(page.number - 1) if page.number > 1 else None,
                    "next": page_url(page.number + 1)
                    if page.number < paginator.num_pages
                    else None,
                },
                "meta": {
                    "current_page": page.number,
                    "from": page.start_index() or None,
                    "last_page": paginator.num_pages,
                    "path": base,
                    "per_page": per_page,
                    "to": page.end_index() or None,
                    "total": paginator.count,
                },
            }
        )


class ServerDetailView(RemoteApiView):
    def get(self, request, uuid):
        server = self.get_server(uuid, allow_transfer_nodes=True)
        return Response(_server_payload(server))


class ServerResetStateView(RemoteApiView):
    """Called by Wings on boot: anything that was mid-install or mid-restore
    when the daemon died is reset to a normal state."""

    def post(self, request):
        restoring = Server.objects.filter(
            node=self.node, status=Server.STATUS_RESTORING_BACKUP
        )
        for server in restoring:
            activity.log(
                "server:backup.restore-failed",
                ip="127.0.0.1",
                subjects=[server],
            )
        Server.objects.filter(
            node=self.node,
            status__in=[Server.STATUS_INSTALLING, Server.STATUS_RESTORING_BACKUP],
        ).update(status=None)
        return no_content()


class ServerInstallView(RemoteApiView):
    def get(self, request, uuid):
        server = self.get_server(uuid)
        egg = server.egg

        # copy_script_from inheritance: container/entry always follow the
        # parent when one is set; the script prefers a non-null own value.
        parent = egg.copy_script_from
        container = parent.script_container if parent else egg.script_container
        entrypoint = parent.script_entry if parent else egg.script_entry
        script = egg.script_install
        if script is None and parent is not None:
            script = parent.script_install

        return Response(
            {"container_image": container, "entrypoint": entrypoint, "script": script}
        )

    def post(self, request, uuid):
        server = self.get_server(uuid)

        data = request.data if isinstance(request.data, dict) else {}
        if "successful" not in data:
            raise serializers.ValidationError(
                {"successful": ["The successful field must be present."]}
            )
        successful = _as_bool(data["successful"], "successful")
        reinstall = _as_bool(data.get("reinstall", False), "reinstall")

        status = None
        if not successful:
            status = (
                Server.STATUS_REINSTALL_FAILED if reinstall else Server.STATUS_INSTALL_FAILED
            )
        if server.status == Server.STATUS_SUSPENDED:
            status = Server.STATUS_SUSPENDED  # suspension always wins

        is_initial_install = server.installed_at is None
        server.status = status
        server.installed_at = timezone.now()
        server.save(update_fields=["status", "installed_at", "updated_at"])

        if is_initial_install:
            from panel.services import mail

            mail.send_server_installed(server)
        return no_content()


def _as_bool(value, field):
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value in ("0", "1", "true", "false"):
        return value in ("1", "true")
    raise serializers.ValidationError({field: [f"The {field} field must be a boolean."]})


class TransferFailureView(RemoteApiView):
    def post(self, request, uuid):
        server = self.get_server(uuid, allow_transfer_nodes=True)
        transfer = server.active_transfer
        if transfer is None:
            raise RemoteConflict("Server is not being transferred.")

        with transaction.atomic():
            transfer.successful = False
            transfer.save(update_fields=["successful", "updated_at"])
            # Roll back the destination side; the server stays where it was.
            new_ids = [transfer.new_allocation, *(transfer.new_additional_allocations or [])]
            Allocation.objects.filter(id__in=new_ids).update(server=None)
        return no_content()


class TransferSuccessView(RemoteApiView):
    def post(self, request, uuid):
        server = self.get_server(uuid, allow_transfer_nodes=True)
        transfer = server.active_transfer
        if transfer is None:
            raise RemoteConflict("Server is not being transferred.")
        if self.node.id != transfer.new_node:
            raise RemoteForbidden()

        old_node = Node.objects.get(id=transfer.old_node)
        with transaction.atomic():
            old_ids = [transfer.old_allocation, *(transfer.old_additional_allocations or [])]
            Allocation.objects.filter(id__in=old_ids).update(server=None)
            server.allocation_id = transfer.new_allocation
            server.node_id = transfer.new_node
            server.save(update_fields=["allocation", "node", "updated_at"])
            transfer.successful = True
            transfer.save(update_fields=["successful", "updated_at"])

        # Best-effort cleanup of the copy left on the source node.
        try:
            server.refresh_from_db()
            stale = Server(uuid=server.uuid)
            stale.node = old_node
            ServerClient(stale).delete()
        except DaemonConnectionError:
            logger.warning(
                "Failed to delete server %s from its old node after transfer %s",
                server.uuid, transfer.id,
            )
        return no_content()
