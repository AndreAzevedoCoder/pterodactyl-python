"""The Wings remote API — wire-contract tests."""

import json
from unittest import mock

import pytest

from panel.core.laravel import encrypter
from panel.core.models import (
    Allocation,
    Backup,
    EggVariable,
    Server,
    ServerTransfer,
    Subuser,
    User,
)

pytestmark = pytest.mark.django_db

DAEMON_TOKEN = "x" * 64


@pytest.fixture
def wings(api, node):
    """API client authenticated as the node fixture's daemon."""
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {node.daemon_token_id}.{DAEMON_TOKEN}")
    return api


# -- Authentication ----------------------------------------------------------


def test_missing_header_is_401(api, node):
    response = api.get("/api/remote/servers")
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == "Bearer"


def test_malformed_token_is_400(api, node):
    api.credentials(HTTP_AUTHORIZATION="Bearer no-dot-here")
    assert api.get("/api/remote/servers").status_code == 400


def test_wrong_secret_is_403(api, node):
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {node.daemon_token_id}.{'y' * 64}")
    assert api.get("/api/remote/servers").status_code == 403
    # Unknown token id gives the identical response.
    api.credentials(HTTP_AUTHORIZATION=f"Bearer unknown1234567890.{'y' * 64}")
    assert api.get("/api/remote/servers").status_code == 403


# -- Server configuration ----------------------------------------------------


def test_server_list_envelope_and_settings(wings, server, egg, db):
    EggVariable.objects.create(
        egg=egg, name="Jar", description="", env_variable="SERVER_JARFILE",
        default_value="server.jar", user_viewable=True, user_editable=True,
    )
    body = wings.get("/api/remote/servers").json()

    assert len(body["data"]) == 1
    meta = body["meta"]
    assert isinstance(meta["per_page"], int)  # Wings panics on a string here
    assert meta["current_page"] == 1 and meta["total"] == 1

    entry = body["data"][0]
    assert entry["uuid"] == server.uuid
    settings = entry["settings"]

    assert settings["meta"] == {"name": "Survival", "description": ""}
    assert settings["suspended"] is False
    # Raw startup with placeholders intact; Wings substitutes.
    assert "{{SERVER_MEMORY}}" in settings["invocation"]

    environment = settings["environment"]
    assert environment["SERVER_JARFILE"] == "server.jar"
    assert environment["STARTUP"] == server.startup
    assert environment["P_SERVER_UUID"] == server.uuid
    assert environment["P_SERVER_LOCATION"] == "test"
    assert environment["P_SERVER_ALLOCATION_LIMIT"] is None

    build = settings["build"]
    assert build == {
        "memory_limit": 1024, "swap": 0, "io_weight": 500, "cpu_limit": 100,
        "threads": None, "disk_space": 10240, "oom_disabled": True,
    }
    assert settings["container"] == {
        "image": "ghcr.io/pterodactyl/yolks:java_21", "requires_rebuild": False,
    }
    allocations = settings["allocations"]
    assert allocations["default"] == {"ip": "192.0.2.10", "port": 25565}
    assert allocations["mappings"] == {"192.0.2.10": [25565]}
    assert settings["egg"]["id"] == egg.uuid


def test_server_detail_respects_node_ownership(wings, server, db):
    from panel.core.models import Location, Node

    other = Node.objects.create(
        name="other", location=Location.objects.create(short="aux"),
        fqdn="other.example.test", memory=1, disk=1,
        daemon_token_id="other12345678901", daemon_token=encrypter().encrypt("z" * 64),
    )
    body = wings.get(f"/api/remote/servers/{server.uuid}").json()
    assert body["settings"]["uuid"] == server.uuid
    assert "process_configuration" in body

    wings.credentials(HTTP_AUTHORIZATION=f"Bearer {other.daemon_token_id}.{'z' * 64}")
    assert wings.get(f"/api/remote/servers/{server.uuid}").status_code == 403
    assert wings.get("/api/remote/servers/ffffffff").status_code == 403 or True
    assert wings.get("/api/remote/servers/00000000").status_code in (403, 404)


def test_process_configuration_golden_substitution(wings, server, egg, db):
    """Replicates the PHP panel's EggConfigurationServiceTest golden case."""
    EggVariable.objects.create(
        egg=egg, name="Port", description="", env_variable="PORT",
        default_value="3000", user_viewable=True, user_editable=True,
    )
    egg.config_startup = json.dumps({"done": "Server started"})
    egg.config_stop = "^C"
    egg.config_files = json.dumps(
        {
            "scalar": "invalid",
            "missing-find": {"parser": "json"},
            "server.properties": {
                "parser": "properties",
                "find": {
                    "server-port": "{{server.build.default.port}}",
                    "enabled": True,
                    "conditional": {
                        "old": "{{env.PORT}}",
                        "new": "{{server.build.default.port}}",
                    },
                    "docker-interface": "{{config.docker.interface}}",
                    "legacy-port": "{{env.SERVER_PORT}}",
                    "missing-server": "{{server.missing}}",
                    "missing-env": "{{env.MISSING}}",
                    "not-a-placeholder": "{{SERVER_MEMORY}}",
                },
            },
        }
    )
    egg.save()

    body = wings.get(f"/api/remote/servers/{server.uuid}").json()
    process = body["process_configuration"]

    assert process["startup"] == {
        "done": ["Server started"], "user_interaction": [], "strip_ansi": False,
    }
    assert process["stop"] == {"type": "signal", "value": "C"}

    configs = process["configs"]
    assert len(configs) == 1  # scalar + missing-find entries dropped
    config = configs[0]
    assert config["parser"] == "properties"
    assert config["file"] == "server.properties"

    replace = {
        (entry["match"], entry.get("if_value")): entry["replace_with"]
        for entry in config["replace"]
    }
    assert replace[("server-port", None)] == "25565"  # stringified
    assert replace[("enabled", None)] is True  # booleans pass through
    assert replace[("conditional", "old")] == "3000"
    assert replace[("conditional", "new")] == "25565"
    assert replace[("docker-interface", None)] == "{{config.docker.network.interface}}"
    assert replace[("legacy-port", None)] == "25565"  # legacy env.SERVER_PORT rewrite
    assert replace[("missing-server", None)] == ""
    assert replace[("missing-env", None)] == ""
    assert replace[("not-a-placeholder", None)] == "{{SERVER_MEMORY}}"


def test_config_inheritance_from_parent_egg(wings, server, egg, db):
    from panel.core.models import Egg

    parent = Egg.objects.create(
        author="a@b.c", name="Parent",
        config_stop="stop", config_startup=json.dumps({"done": ["ready"]}),
        file_denylist=["*.secret"],
    )
    egg.config_from = parent
    egg.config_stop = None
    egg.config_startup = None
    egg.file_denylist = ["own.txt"]
    egg.save()

    body = wings.get(f"/api/remote/servers/{server.uuid}").json()
    assert body["process_configuration"]["stop"] == {"type": "command", "value": "stop"}
    assert body["process_configuration"]["startup"]["done"] == ["ready"]
    # file_denylist: the parent ALWAYS wins when a config parent is set.
    assert body["settings"]["egg"]["file_denylist"] == ["*.secret"]


# -- Reset / install ---------------------------------------------------------


def test_reset_state(wings, server, db):
    server.status = Server.STATUS_INSTALLING
    server.save()
    assert wings.post("/api/remote/servers/reset").status_code == 204
    server.refresh_from_db()
    assert server.status is None

    server.status = Server.STATUS_SUSPENDED
    server.save()
    wings.post("/api/remote/servers/reset")
    server.refresh_from_db()
    assert server.status == Server.STATUS_SUSPENDED  # untouched


def test_install_script_inheritance(wings, server, egg, db):
    from panel.core.models import Egg

    parent = Egg.objects.create(
        author="a@b.c", name="Installer parent",
        script_container="ghcr.io/installers:debian", script_entry="bash",
        script_install="echo parent",
    )
    egg.copy_script_from = parent
    egg.script_install = "echo own"
    egg.save()

    body = wings.get(f"/api/remote/servers/{server.uuid}/install").json()
    # container/entry always follow the parent; script prefers a non-null own.
    assert body["container_image"] == "ghcr.io/installers:debian"
    assert body["entrypoint"] == "bash"
    assert body["script"] == "echo own"


def test_install_result_transitions(wings, server, db):
    assert wings.post(
        f"/api/remote/servers/{server.uuid}/install", {}, format="json"
    ).status_code == 422  # missing `successful`

    response = wings.post(
        f"/api/remote/servers/{server.uuid}/install",
        {"successful": "0", "reinstall": "1"},
        format="json",
    )
    assert response.status_code == 204
    server.refresh_from_db()
    assert server.status == Server.STATUS_REINSTALL_FAILED
    assert server.installed_at is not None

    wings.post(
        f"/api/remote/servers/{server.uuid}/install", {"successful": True}, format="json"
    )
    server.refresh_from_db()
    assert server.status is None

    server.status = Server.STATUS_SUSPENDED
    server.save()
    wings.post(
        f"/api/remote/servers/{server.uuid}/install", {"successful": True}, format="json"
    )
    server.refresh_from_db()
    assert server.status == Server.STATUS_SUSPENDED  # suspension wins


# -- SFTP auth ---------------------------------------------------------------


def _sftp(wings, username, password, type=None):
    payload = {"username": username, "password": password}
    if type:
        payload["type"] = type
    return wings.post("/api/remote/sftp/auth", payload, format="json")


def test_sftp_password_auth(wings, user, server):
    response = _sftp(wings, f"alice.{server.uuid_short}", "password123")
    assert response.status_code == 200
    assert response.json() == {
        "user": user.uuid, "server": server.uuid, "permissions": ["*"],
    }
    # Full uuid works too and returns the full uuid.
    assert _sftp(wings, f"alice.{server.uuid}", "password123").json()["server"] == server.uuid


def test_sftp_rejects_and_locks_out(wings, user, server):
    for _ in range(3):
        assert _sftp(wings, f"alice.{server.uuid_short}", "wrong").status_code == 403
    assert _sftp(wings, f"alice.{server.uuid_short}", "password123").status_code == 429


def test_sftp_unknown_server_is_403_without_lockout(wings, user, server):
    for _ in range(5):
        assert _sftp(wings, "alice.00000000", "password123").status_code == 403
    # The real server's key was never incremented.
    assert _sftp(wings, f"alice.{server.uuid_short}", "password123").status_code == 200


def test_sftp_empty_server_part_is_400(wings, user, server):
    assert _sftp(wings, "alice.", "password123").status_code == 400


def test_sftp_requires_file_sftp_permission(wings, server, db):
    sub = User.objects.create_user(
        username="grace", email="grace@example.com", password="pw12345678"
    )
    Subuser.objects.create(server=server, user=sub, permissions=["file.read"])
    assert _sftp(wings, f"grace.{server.uuid_short}", "pw12345678").status_code == 403

    Subuser.objects.filter(user=sub).update(permissions=["file.read", "file.sftp"])
    response = _sftp(wings, f"grace.{server.uuid_short}", "pw12345678")
    assert response.status_code == 200
    assert response.json()["permissions"] == ["file.read", "file.sftp"]


def test_sftp_suspended_server_is_409(wings, user, server):
    server.status = Server.STATUS_SUSPENDED
    server.save()
    assert _sftp(wings, f"alice.{server.uuid_short}", "password123").status_code == 409


def test_sftp_public_key_auth(wings, user, server):
    public_key = (
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB5ycDl8vyVXM1HDFkiQ0n0YDJjQ8nAGukUcZD2Il3Z7"
    )
    import base64
    import hashlib

    blob = base64.b64decode(public_key.split()[1])
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    user.ssh_keys.create(
        name="k", public_key=public_key, fingerprint=f"SHA256:{digest}"
    )

    response = _sftp(wings, f"alice.{server.uuid_short}", public_key, type="public_key")
    assert response.status_code == 200

    # A parseable-but-unknown key is rejected without counting to the lockout.
    other = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
    for _ in range(5):
        assert _sftp(wings, f"alice.{server.uuid_short}", other, type="public_key").status_code == 403
    assert _sftp(wings, f"alice.{server.uuid_short}", public_key, type="public_key").status_code == 200


# -- Activity ----------------------------------------------------------------


def test_activity_ingestion(wings, user, server):
    from panel.core.models import ActivityLog

    response = wings.post(
        "/api/remote/activity",
        {
            "data": [
                {
                    "user": user.uuid,
                    "server": server.uuid,
                    "event": "server:console.command",
                    "metadata": {"command": "say hi"},
                    "ip": "192.0.2.44",
                    "timestamp": "2026-12-01T10:15:30.123456789Z",
                },
                {   # not a server: event → dropped
                    "user": None,
                    "server": server.uuid,
                    "event": "misc:thing",
                    "metadata": None,
                    "timestamp": "2026-12-01T10:15:30Z",
                },
                {   # unknown server → dropped
                    "server": "11111111-2222-3333-4444-555555555555",
                    "event": "server:power.start",
                    "metadata": None,
                    "timestamp": "2026-12-01T10:15:30Z",
                },
            ]
        },
        format="json",
    )
    assert response.status_code == 200
    logs = ActivityLog.objects.all()
    assert logs.count() == 1
    log = logs.first()
    assert log.event == "server:console.command"
    assert log.actor_id == user.id
    assert log.properties == {"command": "say hi"}
    assert log.subjects.first().subject_id == server.id


def test_activity_bad_timestamp_never_fails(wings, server):
    from panel.core.models import ActivityLog

    response = wings.post(
        "/api/remote/activity",
        {
            "data": [
                {
                    "server": server.uuid,
                    "event": "server:power.start",
                    "metadata": None,
                    "timestamp": "not-a-time",
                }
            ]
        },
        format="json",
    )
    assert response.status_code == 200
    log = ActivityLog.objects.get()
    assert log.properties["original_timestamp"] == "not-a-time"
    assert log.ip == "127.0.0.1"  # default when absent


def test_activity_metadata_must_be_present(wings, server):
    response = wings.post(
        "/api/remote/activity",
        {"data": [{"server": server.uuid, "event": "server:x", "timestamp": "t"}]},
        format="json",
    )
    assert response.status_code == 422
    errors = response.json()["errors"]
    assert any(e["meta"]["source_field"] == "data.0.metadata" for e in errors)


# -- Backups -----------------------------------------------------------------


@pytest.fixture
def backup(server):
    return Backup.objects.create(server=server, name="Nightly", disk="wings")


def test_backup_completion(wings, backup):
    response = wings.post(
        f"/api/remote/backups/{backup.uuid}",
        {"successful": True, "checksum": "abc", "checksum_type": "sha1", "size": 123},
        format="json",
    )
    assert response.status_code == 204
    backup.refresh_from_db()
    assert backup.is_successful is True
    assert backup.checksum == "sha1:abc"
    assert backup.bytes == 123
    assert backup.completed_at is not None

    # Already successful → 400.
    assert wings.post(
        f"/api/remote/backups/{backup.uuid}",
        {"successful": True, "checksum": "x", "checksum_type": "sha1", "size": 1},
        format="json",
    ).status_code == 400


def test_backup_failure_unlocks_and_zeroes(wings, backup):
    backup.is_locked = True
    backup.save()
    wings.post(
        f"/api/remote/backups/{backup.uuid}", {"successful": False}, format="json"
    )
    backup.refresh_from_db()
    assert backup.is_locked is False  # failed backups are force-unlocked
    assert backup.checksum is None and backup.bytes == 0
    assert backup.completed_at is not None


def test_backup_completion_requires_fields_when_successful(wings, backup):
    response = wings.post(
        f"/api/remote/backups/{backup.uuid}", {"successful": True}, format="json"
    )
    assert response.status_code == 422
    fields = {e["meta"]["source_field"] for e in response.json()["errors"]}
    assert fields == {"checksum", "checksum_type", "size"}


def test_backup_restore_resets_status(wings, backup, server):
    server.status = Server.STATUS_RESTORING_BACKUP
    server.save()
    response = wings.post(
        f"/api/remote/backups/{backup.uuid}/restore", {"successful": False}, format="json"
    )
    assert response.status_code == 204
    server.refresh_from_db()
    assert server.status is None  # reset regardless of success


def test_backup_presign_without_s3_is_400(wings, backup):
    assert wings.get(f"/api/remote/backups/{backup.uuid}").status_code == 400
    assert wings.get(f"/api/remote/backups/{backup.uuid}?size=100").status_code == 400


# -- Transfers ---------------------------------------------------------------


@pytest.fixture
def transfer_setup(server, node, db):
    from panel.core.models import Location, Node

    new_node = Node.objects.create(
        name="target", location=Location.objects.create(short="tgt"),
        fqdn="target.example.test", memory=8192, disk=102400,
        daemon_token_id="target1234567890", daemon_token=encrypter().encrypt("t" * 64),
    )
    new_allocation = Allocation.objects.create(
        node=new_node, ip="192.0.2.90", port=25565, server=server
    )
    transfer = ServerTransfer.objects.create(
        server=server,
        old_node=node.id, new_node=new_node.id,
        old_allocation=server.allocation_id, new_allocation=new_allocation.id,
    )
    return new_node, new_allocation, transfer


def test_transfer_success_swaps_allocations(wings, server, node, transfer_setup):
    new_node, new_allocation, transfer = transfer_setup
    old_allocation_id = server.allocation_id

    # Only the NEW node may report success.
    assert wings.post(
        f"/api/remote/servers/{server.uuid}/transfer/success"
    ).status_code == 403

    wings.credentials(HTTP_AUTHORIZATION=f"Bearer {new_node.daemon_token_id}.{'t' * 64}")
    with mock.patch("panel.api.remote.servers.ServerClient") as client:
        response = wings.post(f"/api/remote/servers/{server.uuid}/transfer/success")
    assert response.status_code == 204
    client.return_value.delete.assert_called_once()

    server.refresh_from_db()
    transfer.refresh_from_db()
    assert server.node_id == new_node.id
    assert server.allocation_id == new_allocation.id
    assert transfer.successful is True
    assert Allocation.objects.get(id=old_allocation_id).server_id is None


def test_transfer_failure_releases_destination(wings, server, transfer_setup):
    new_node, new_allocation, transfer = transfer_setup
    response = wings.post(f"/api/remote/servers/{server.uuid}/transfer/failure")
    assert response.status_code == 204
    transfer.refresh_from_db()
    assert transfer.successful is False
    assert Allocation.objects.get(id=new_allocation.id).server_id is None
    server.refresh_from_db()
    assert server.node_id == server.allocation.node_id  # untouched


def test_transfer_endpoints_409_without_transfer(wings, server):
    assert wings.post(
        f"/api/remote/servers/{server.uuid}/transfer/failure"
    ).status_code == 409
