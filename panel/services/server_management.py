"""
Administrative server lifecycle operations: suspension, reinstall, deletion.
"""

import logging

from django.db import transaction

from panel.core.models import Server
from panel.services import database_management
from panel.services.wings import DaemonConnectionError, ServerClient

logger = logging.getLogger(__name__)


def suspend(server: Server):
    if server.is_suspended():
        return
    server.status = Server.STATUS_SUSPENDED
    server.save(update_fields=["status", "updated_at"])
    ServerClient(server).sync()


def unsuspend(server: Server):
    if not server.is_suspended():
        return
    server.status = None
    server.save(update_fields=["status", "updated_at"])
    ServerClient(server).sync()


def reinstall(server: Server):
    server.status = Server.STATUS_INSTALLING
    server.save(update_fields=["status", "updated_at"])
    ServerClient(server).reinstall()


def delete(server: Server, *, force: bool = False):
    """Remove the server from its daemon and the panel.

    Without ``force`` a daemon failure aborts the deletion; with it, daemon and
    database-host errors are logged and the panel records are removed anyway.
    """
    try:
        ServerClient(server).delete()
    except DaemonConnectionError as exc:
        # A 404 from Wings means "already gone" and is always tolerated; any
        # other failure only passes in force mode.
        if not force and exc.status_code != 404:
            raise
        logger.warning("Daemon error tolerated while deleting server %s: %s", server.uuid, exc)

    with transaction.atomic():
        for database in server.databases.select_related("database_host"):
            try:
                database_management.delete_database(
                    database.database_host,
                    database.database,
                    database.username,
                    database.remote,
                )
            except Exception:
                if not force:
                    raise
                logger.warning(
                    "Failed to drop database %s while force-deleting server %s",
                    database.database, server.uuid,
                )
            database.delete()

        server.allocations.update(server=None, notes=None)
        server.backups.all().delete()
        server.delete()
