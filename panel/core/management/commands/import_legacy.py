"""
Import data from a legacy Laravel/MySQL panel database into this PostgreSQL
one: ``manage.py import_legacy`` with the source configured as the ``legacy``
database alias (LEGACY_DB_* environment variables).

MySQL behaviors that cannot be carried over blindly are normalized here:

* **Zero dates** — MySQL happily stores ``0000-00-00 00:00:00``; Postgres (and
  Python) reject it. Zero/invalid dates become NULL.
* **Naive datetimes** — Laravel stored UTC wall-clock times in ``timestamp``
  columns; they are made timezone-aware as UTC.
* **tinyint booleans** — ``0``/``1`` ints become real booleans.
* **JSON in text columns** — MySQL returns JSON/longtext columns as strings;
  they are parsed (invalid JSON falls back to a sensible default).
* **Case-insensitive collation** — ``utf8mb4_unicode_ci`` allowed
  ``Admin@x.com`` and ``admin@x.com`` to be "unique". Usernames and emails are
  lowercased, and the import aborts with a clear report if that folding would
  collide.
* **Sequences** — rows keep their primary keys, so Postgres sequences are
  reset afterwards (MySQL's AUTO_INCREMENT state does not carry over).

Primary keys are preserved, so the import must run into an empty database.
"""

import json
from datetime import datetime, timezone as dt_timezone

from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import connections, router, transaction

from panel.core import models as m

# ---------------------------------------------------------------------------
# Value normalizers


def dt(value):
    """MySQL datetime → aware datetime or None (zero dates become NULL)."""
    if value is None or value == "" or (isinstance(value, str) and value.startswith("0000-00-00")):
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt_timezone.utc)
    return value


def boolean(value):
    return bool(value) if value is not None else False


def json_value(default):
    def parse(value):
        if value is None:
            return default
        if isinstance(value, (dict, list)):
            return value
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default

    return parse


def lower(value):
    return value.lower() if isinstance(value, str) else value


IDENTITY = lambda value: value  # noqa: E731

# ---------------------------------------------------------------------------
# Table specs: (model, legacy table, {legacy column: (field, normalizer)}).
# Columns absent from the legacy database (newer 2.x additions) are skipped
# automatically, so dumps from both 1.x and 2.x panels import.

SPECS = [
    (m.User, "users", {
        "id": "id", "external_id": "external_id", "uuid": "uuid",
        "username": ("username", lower), "email": ("email", lower),
        "name_first": "name_first", "name_last": "name_last",
        "password": "password", "remember_token": "remember_token",
        "language": "language", "root_admin": ("root_admin", boolean),
        "use_totp": ("use_totp", boolean), "totp_secret": "totp_secret",
        "totp_authenticated_at": ("totp_authenticated_at", dt),
        "gravatar": ("gravatar", boolean), "avatar": "avatar",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Location, "locations", {
        "id": "id", "short": "short", "long": "long",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Node, "nodes", {
        "id": "id", "uuid": "uuid", "public": "public", "name": "name",
        "description": "description", "location_id": "location_id",
        "fqdn": "fqdn", "scheme": "scheme",
        "behind_proxy": ("behind_proxy", boolean),
        "maintenance_mode": ("maintenance_mode", boolean),
        "memory": "memory", "memory_overallocate": "memory_overallocate",
        "disk": "disk", "disk_overallocate": "disk_overallocate",
        "upload_size": "upload_size",
        "daemon_token_id": "daemon_token_id", "daemon_token": "daemon_token",
        "daemonListen": "daemon_listen", "daemonSFTP": "daemon_sftp",
        "daemonBase": "daemon_base",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.DatabaseHost, "database_hosts", {
        "id": "id", "name": "name", "host": "host", "port": "port",
        "username": "username", "password": "password",
        "max_databases": "max_databases", "node_id": "node_id",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Mount, "mounts", {
        "id": "id", "uuid": "uuid", "name": "name", "description": "description",
        "source": "source", "target": "target",
        "read_only": ("read_only", boolean),
        "user_mountable": ("user_mountable", boolean),
    }),
    (m.Tag, "tags", {
        "id": "id", "name": "name", "slug": ("slug", lower), "color": "color",
        "legacy_nest_id": "legacy_nest_id",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Egg, "eggs", {
        "id": "id", "uuid": "uuid", "nest_id": "nest_id", "author": "author",
        "name": "name", "description": "description",
        "features": ("features", json_value(None)),
        "docker_images": ("docker_images", json_value(None)),
        "file_denylist": ("file_denylist", json_value(None)),
        "update_url": "update_url", "config_files": "config_files",
        "config_startup": "config_startup", "config_logs": "config_logs",
        "config_stop": "config_stop", "startup": "startup",
        "script_container": "script_container", "script_entry": "script_entry",
        "script_is_privileged": ("script_is_privileged", boolean),
        "script_install": "script_install",
        "force_outgoing_ip": ("force_outgoing_ip", boolean),
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
        # config_from / copy_script_from are self-references, applied in a
        # second pass once every egg row exists.
    }),
    (m.EggVariable, "egg_variables", {
        "id": "id", "egg_id": "egg_id", "name": "name",
        "description": "description", "env_variable": "env_variable",
        "default_value": "default_value",
        "user_viewable": ("user_viewable", boolean),
        "user_editable": ("user_editable", boolean),
        "rules": "rules", "sort_order": "sort_order",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Allocation, "allocations", {
        "id": "id", "node_id": "node_id", "ip": "ip", "ip_alias": "ip_alias",
        "port": "port", "notes": "notes",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
        # server_id is circular with servers.allocation_id; second pass.
    }),
    (m.Server, "servers", {
        "id": "id", "external_id": "external_id", "uuid": "uuid",
        "uuidShort": "uuid_short", "node_id": "node_id", "name": "name",
        "description": "description", "status": "status",
        "skip_scripts": ("skip_scripts", boolean), "owner_id": "owner_id",
        "memory": "memory", "swap": "swap", "disk": "disk", "io": "io",
        "cpu": "cpu", "threads": "threads",
        "oom_disabled": ("oom_disabled", boolean),
        "allocation_id": "allocation_id", "nest_id": "nest_id",
        "egg_id": "egg_id", "startup": "startup", "image": "image",
        "allocation_limit": "allocation_limit",
        "database_limit": "database_limit", "backup_limit": "backup_limit",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
        "installed_at": ("installed_at", dt),
    }),
    (m.ServerVariable, "server_variables", {
        "id": "id", "server_id": "server_id", "variable_id": "variable_id",
        "variable_value": "variable_value",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Subuser, "subusers", {
        "id": "id", "user_id": "user_id", "server_id": "server_id",
        "permissions": ("permissions", json_value([])),
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Schedule, "schedules", {
        "id": "id", "server_id": "server_id", "name": "name",
        "cron_day_of_week": "cron_day_of_week", "cron_month": "cron_month",
        "cron_day_of_month": "cron_day_of_month", "cron_hour": "cron_hour",
        "cron_minute": "cron_minute",
        "is_active": ("is_active", boolean),
        "is_processing": ("is_processing", boolean),
        "only_when_online": ("only_when_online", boolean),
        "last_run_at": ("last_run_at", dt), "next_run_at": ("next_run_at", dt),
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Task, "tasks", {
        "id": "id", "schedule_id": "schedule_id", "sequence_id": "sequence_id",
        "action": "action", "payload": "payload", "time_offset": "time_offset",
        "is_queued": ("is_queued", boolean),
        "continue_on_failure": ("continue_on_failure", boolean),
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Database, "databases", {
        "id": "id", "server_id": "server_id",
        "database_host_id": "database_host_id", "database": "database",
        "username": "username", "remote": "remote", "password": "password",
        "max_connections": "max_connections",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.Backup, "backups", {
        "id": "id", "server_id": "server_id", "uuid": "uuid",
        "upload_id": "upload_id",
        "is_successful": ("is_successful", boolean),
        "is_locked": ("is_locked", boolean), "name": "name",
        # Legacy ignored_files is a raw text blob of newline-separated globs,
        # though some rows hold JSON arrays. Accept both.
        "ignored_files": ("ignored_files", lambda v: json_value([])(v) if isinstance(v, (list, type(None))) or (isinstance(v, str) and v.startswith("[")) else [line for line in str(v).splitlines() if line]),
        "disk": "disk", "checksum": "checksum", "bytes": "bytes",
        "completed_at": ("completed_at", dt),
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
        "deleted_at": ("deleted_at", dt),
    }),
    (m.ServerTransfer, "server_transfers", {
        "id": "id", "server_id": "server_id",
        "successful": ("successful", lambda v: None if v is None else bool(v)),
        "old_node": "old_node", "new_node": "new_node",
        "old_allocation": "old_allocation", "new_allocation": "new_allocation",
        "old_additional_allocations": ("old_additional_allocations", json_value(None)),
        "new_additional_allocations": ("new_additional_allocations", json_value(None)),
        "archived": ("archived", boolean),
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.ApiKey, "api_keys", {
        "id": "id", "user_id": "user_id", "key_type": "key_type",
        "identifier": "identifier", "token": "token",
        "allowed_ips": ("allowed_ips", json_value(None)),
        "memo": "memo", "last_used_at": ("last_used_at", dt),
        "expires_at": ("expires_at", dt),
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
        "r_servers": "r_servers", "r_nodes": "r_nodes",
        "r_allocations": "r_allocations", "r_users": "r_users",
        "r_locations": "r_locations", "r_nests": "r_nests", "r_eggs": "r_eggs",
        "r_database_hosts": "r_database_hosts",
        "r_server_databases": "r_server_databases",
    }),
    (m.RecoveryToken, "recovery_tokens", {
        "id": "id", "user_id": "user_id", "token": "token",
        "created_at": ("created_at", dt),
    }),
    (m.UserSSHKey, "user_ssh_keys", {
        "id": "id", "user_id": "user_id", "name": "name",
        "fingerprint": "fingerprint", "public_key": "public_key",
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
        "deleted_at": ("deleted_at", dt),
    }),
    (m.Setting, "settings", {"id": "id", "key": "key", "value": "value"}),
    (m.Extension, "extensions", {
        "id": "id", "identifier": "identifier", "version": "version",
        "enabled": ("enabled", boolean), "error": "error",
        "error_phase": "error_phase", "errored_at": ("errored_at", dt),
        "created_at": ("created_at", dt), "updated_at": ("updated_at", dt),
    }),
    (m.ActivityLog, "activity_logs", {
        "id": "id", "batch": "batch", "event": "event", "ip": "ip",
        "description": "description", "actor_type": "actor_type",
        "actor_id": "actor_id", "api_key_id": "api_key_id",
        "properties": ("properties", json_value({})),
        "timestamp": ("timestamp", dt),
    }),
    (m.ActivityLogSubject, "activity_log_subjects", {
        "id": "id", "activity_log_id": "activity_log_id",
        "subject_type": "subject_type", "subject_id": "subject_id",
    }),
    (m.Taggable, "taggables", {
        "tag_id": "tag_id", "kind": "kind",
        "taggable_type": "taggable_type", "taggable_id": "taggable_id",
    }),
    (m.Egg.mounts.through, "egg_mount", {"egg_id": "egg_id", "mount_id": "mount_id"}),
    (m.Mount.nodes.through, "mount_node", {"node_id": "node_id", "mount_id": "mount_id"}),
    (m.Server.mounts.through, "mount_server", {"server_id": "server_id", "mount_id": "mount_id"}),
]


class Command(BaseCommand):
    help = (
        "Import data from a legacy Laravel/MySQL panel database (the 'legacy' "
        "database alias) into this one. The target must be empty."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--source", default="legacy",
            help="Database alias to read from (default: legacy).",
        )

    def handle(self, *args, **options):
        alias = options["source"]
        if alias not in connections.databases:
            raise CommandError(
                f"No '{alias}' database is configured. Set the LEGACY_DB_* "
                "environment variables (see README)."
            )

        if m.User.objects.exists() or m.Server.objects.exists():
            raise CommandError("The target database is not empty; refusing to import.")

        source = connections[alias]
        self._check_case_collisions(source)
        with transaction.atomic():
            for model, table, columns in SPECS:
                self._copy_table(source, model, table, columns)
            self._apply_second_passes(source)

        self._reset_sequences()
        self.stdout.write(self.style.SUCCESS("Legacy import completed."))

    # -- helpers -------------------------------------------------------------

    def _fetch(self, source, table, wanted_columns):
        with source.cursor() as cursor:
            try:
                cursor.execute(f"SELECT * FROM {source.ops.quote_name(table)}")
            except Exception:
                return None, None  # table absent in this legacy version
            names = [col[0] for col in cursor.description]
            rows = cursor.fetchall()
        return names, rows

    def _copy_table(self, source, model, table, columns):
        names, rows = self._fetch(source, table, columns)
        if names is None:
            self.stdout.write(f"  {table}: not present in legacy database, skipped")
            return

        instances = []
        for row in rows:
            data = dict(zip(names, row))
            kwargs = {}
            for legacy_column, spec in columns.items():
                if legacy_column not in data:
                    continue  # column added after this legacy version
                field, normalize = spec if isinstance(spec, tuple) else (spec, IDENTITY)
                kwargs[field] = normalize(data[legacy_column])
            instances.append(model(**kwargs))

        model.objects.bulk_create(instances, batch_size=500)
        self.stdout.write(f"  {table}: {len(instances)} rows")

    def _apply_second_passes(self, source):
        """Relations that are circular or self-referential in the legacy data."""
        # allocations.server_id <-> servers.allocation_id
        names, rows = self._fetch(source, "allocations", None)
        if names:
            index_id, index_server = names.index("id"), names.index("server_id")
            assignments = {
                row[index_id]: row[index_server] for row in rows if row[index_server]
            }
            allocations = m.Allocation.objects.filter(id__in=assignments).in_bulk()
            for allocation_id, server_id in assignments.items():
                allocations[allocation_id].server_id = server_id
            m.Allocation.objects.bulk_update(allocations.values(), ["server"], batch_size=500)

        # eggs.config_from / eggs.copy_script_from (self-FKs)
        names, rows = self._fetch(source, "eggs", None)
        if names:
            index_id = names.index("id")
            index_config = names.index("config_from") if "config_from" in names else None
            index_script = names.index("copy_script_from") if "copy_script_from" in names else None
            eggs = m.Egg.objects.in_bulk()
            changed = []
            for row in rows:
                egg = eggs.get(row[index_id])
                if egg is None:
                    continue
                if index_config is not None and row[index_config]:
                    egg.config_from_id = row[index_config]
                if index_script is not None and row[index_script]:
                    egg.copy_script_from_id = row[index_script]
                if egg.config_from_id or egg.copy_script_from_id:
                    changed.append(egg)
            m.Egg.objects.bulk_update(
                changed, ["config_from", "copy_script_from"], batch_size=500
            )

    def _check_case_collisions(self, source):
        """Lowercasing may merge values MySQL's collation kept 'distinct'.

        Checked against the legacy rows up front so the operator gets a clear
        report instead of a mid-import constraint violation.
        """
        names, rows = self._fetch(source, "users", None)
        if names is None:
            return

        problems = []
        for field in ("username", "email"):
            index = names.index(field)
            seen: dict[str, int] = {}
            for row in rows:
                value = (row[index] or "").lower()
                seen[value] = seen.get(value, 0) + 1
            problems += [
                f"{field} {value!r} ({count} users)"
                for value, count in seen.items()
                if count > 1
            ]

        if problems:
            raise CommandError(
                "Case-folding collisions must be resolved in the legacy database "
                "before importing: " + ", ".join(problems)
            )

    def _reset_sequences(self):
        """Rows kept their legacy primary keys; bump Postgres sequences past them."""
        connection = connections[router.db_for_write(m.User)]
        models = [spec[0] for spec in SPECS]
        statements = connection.ops.sequence_reset_sql(no_style(), models)
        with connection.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)
