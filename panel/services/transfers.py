"""
Server transfer initiation. The panel tells the SOURCE node to push the
server's data to the target node's /api/transfers endpoint, authenticating
with a 15-minute JWT signed with the TARGET node's daemon token (the target
validates it on arrival). The Wings callbacks in /api/remote finish the job.
"""

from django.db import transaction

from panel.api.exceptions import DisplayException, ServerStateConflict
from panel.core.models import Allocation, Node, Server, ServerTransfer
from panel.services import node_jwt
from panel.services.wings import DaemonConnection, DaemonConnectionError


def initiate(server: Server, node: Node, allocation_id: int,
             additional_allocation_ids: list[int] | None = None) -> ServerTransfer:
    additional_allocation_ids = additional_allocation_ids or []

    if not server.is_installed() or server.status == Server.STATUS_RESTORING_BACKUP:
        raise ServerStateConflict(server)
    if server.active_transfer is not None:
        raise DisplayException("This server is already being transferred.")
    if node.id == server.node_id:
        raise DisplayException("The server is already on that node.")

    wanted = [allocation_id, *additional_allocation_ids]
    free = Allocation.objects.filter(id__in=wanted, node=node, server__isnull=True)
    if free.count() != len(set(wanted)):
        raise DisplayException(
            "One or more of the requested allocations is not available on the target node."
        )

    with transaction.atomic():
        transfer = ServerTransfer.objects.create(
            server=server,
            old_node=server.node_id,
            new_node=node.id,
            old_allocation=server.allocation_id,
            new_allocation=allocation_id,
            old_additional_allocations=list(
                server.allocations.exclude(id=server.allocation_id).values_list(
                    "id", flat=True
                )
            ),
            new_additional_allocations=additional_allocation_ids,
        )
        # Reserve the destination; the failure callback releases it.
        Allocation.objects.filter(id__in=wanted).update(server=server)

    token = node_jwt.issue(
        node,
        scope=node_jwt.SCOPE_TRANSFER,
        identified_by=server.uuid,
        ttl_seconds=900,
        subject=server.uuid,
    )
    try:
        DaemonConnection.for_node(server.node).request(
            "POST",
            f"/api/servers/{server.uuid}/transfer",
            json={
                "server_id": server.uuid,
                "url": f"{node.connection_address}/api/transfers",
                # The literal "Bearer " prefix travels inside the JSON string.
                "token": f"Bearer {token}",
                "server": {"uuid": server.uuid, "start_on_completion": False},
            },
        )
    except DaemonConnectionError:
        with transaction.atomic():
            Allocation.objects.filter(id__in=wanted).update(server=None)
            transfer.delete()
        raise

    return transfer
