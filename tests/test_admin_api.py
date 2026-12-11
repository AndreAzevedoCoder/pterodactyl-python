"""Admin API: auth gate, eggs (incl. import/export), tags, mounts, database
hosts, settings, API keys, transfers, and the admin extras."""

from unittest import mock

import pytest

from panel.core.laravel import encrypter
from panel.core.models import (
    Allocation,
    ApiKey,
    Egg,
    EggVariable,
    Location,
    Mount,
    Node,
    Setting,
    Tag,
    Taggable,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_api(api, admin):
    """Session-authenticated root admin (the primary admin API credential)."""
    api.force_authenticate(admin)
    return api


# -- Auth gate -----------------------------------------------------------------


def test_requires_root_admin(api, user):
    api.force_authenticate(user)
    assert api.get("/api/admin/eggs").status_code == 403


def test_rejects_application_keys(api, admin):
    secret = "s" * 32
    key = ApiKey.objects.create(
        user=admin, key_type=ApiKey.TYPE_APPLICATION,
        identifier=ApiKey.generate_identifier(ApiKey.TYPE_APPLICATION),
        token=encrypter().encrypt(secret),
    )
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {key.identifier}{secret}")
    assert api.get("/api/admin/eggs").status_code == 403


def test_accepts_account_keys_but_not_for_session_only_routes(api, admin, node):
    secret = "c" * 32
    key = ApiKey.objects.create(
        user=admin, key_type=ApiKey.TYPE_ACCOUNT,
        identifier=ApiKey.generate_identifier(ApiKey.TYPE_ACCOUNT),
        token=encrypter().encrypt(secret),
    )
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {key.identifier}{secret}")
    assert api.get("/api/admin/eggs").status_code == 200
    # The node configuration leaks the daemon secret: session only.
    assert api.get(f"/api/admin/nodes/{node.id}/configuration").status_code == 403


def test_session_can_read_node_configuration(admin_api, node):
    body = admin_api.get(f"/api/admin/nodes/{node.id}/configuration").json()
    assert body["token"] == "x" * 64


# -- Eggs ------------------------------------------------------------------------


def test_egg_crud_with_docker_image_string(admin_api):
    created = admin_api.post(
        "/api/admin/eggs",
        {
            "name": "Vanilla",
            "docker_images": "Java 21|ghcr.io/yolks:java_21\nghcr.io/yolks:java_17",
            "startup": "java -jar server.jar",
            "config_stop": "stop",
        },
        format="json",
    )
    assert created.status_code == 201, created.json()
    body = created.json()
    assert body["docker_images"] == {
        "Java 21": "ghcr.io/yolks:java_21",
        "ghcr.io/yolks:java_17": "ghcr.io/yolks:java_17",
    }
    egg_id = body["id"]

    updated = admin_api.put(
        f"/api/admin/eggs/{egg_id}",
        {
            "name": "Vanilla+",
            "docker_images": {"Java": "ghcr.io/yolks:java_21"},
            "startup": "java -jar vanilla.jar",
            "config_startup": '{"done": ["Done"]}',
        },
        format="json",
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Vanilla+"

    bad_json = admin_api.put(
        f"/api/admin/eggs/{egg_id}",
        {
            "name": "x", "docker_images": {"j": "i"}, "startup": "s",
            "config_files": "{not json",
        },
        format="json",
    )
    assert bad_json.status_code == 400

    assert admin_api.delete(f"/api/admin/eggs/{egg_id}").status_code == 204


def test_egg_delete_guards(admin_api, server, egg):
    assert admin_api.delete(f"/api/admin/eggs/{egg.id}").status_code == 400  # has servers


def test_egg_variables_crud_and_reorder(admin_api, egg):
    created = admin_api.post(
        f"/api/admin/eggs/{egg.id}/variables",
        {
            "name": "Jar File", "env_variable": "SERVER_JARFILE",
            "rules": "required|string|max:20", "default_value": "server.jar",
            "user_viewable": True, "user_editable": True,
        },
        format="json",
    )
    assert created.status_code == 201
    first = created.json()["id"]

    # Reserved names are rejected.
    reserved = admin_api.post(
        f"/api/admin/eggs/{egg.id}/variables",
        {"name": "Mem", "env_variable": "SERVER_MEMORY", "rules": "required",
         "default_value": ""},
        format="json",
    )
    assert reserved.status_code == 400

    second = admin_api.post(
        f"/api/admin/eggs/{egg.id}/variables",
        {"name": "Mode", "env_variable": "GAME_MODE", "rules": "required|in:a,b",
         "default_value": "a"},
        format="json",
    ).json()["id"]

    reordered = admin_api.put(
        f"/api/admin/eggs/{egg.id}/variables/reorder",
        {"order": [second, first]},
        format="json",
    )
    assert [v["id"] for v in reordered.json()] == [second, first]

    updated = admin_api.put(
        f"/api/admin/eggs/{egg.id}/variables/{first}",
        {"name": "Jar", "env_variable": "SERVER_JARFILE",
         "rules": "required|string", "default_value": "paper.jar"},
        format="json",
    )
    assert updated.status_code == 200
    assert updated.json()["default_value"] == "paper.jar"

    assert admin_api.delete(
        f"/api/admin/eggs/{egg.id}/variables/{second}"
    ).status_code == 204


def test_egg_export_import_roundtrip(admin_api, egg, db):
    EggVariable.objects.create(
        egg=egg, name="Jar", description="The jar.", env_variable="SERVER_JARFILE",
        default_value="server.jar", user_viewable=True, user_editable=True,
        rules="required|string",
    )
    tag = Tag.objects.create(name="Minecraft", slug="minecraft")
    Taggable.objects.create(tag=tag, kind="egg", taggable_type="egg", taggable_id=egg.id)
    egg.config_stop = "stop"
    egg.config_startup = '{"done": ["Done"]}'
    egg.save()

    exported = admin_api.get(f"/api/admin/eggs/{egg.id}/export")
    assert exported.status_code == 200
    assert "attachment" in exported["Content-Disposition"]
    import json as jsonlib

    document = jsonlib.loads(exported.content)
    assert document["meta"]["version"] == "PTDL_v2"
    assert document["tags"] == ["minecraft"]
    assert document["variables"][0]["env_variable"] == "SERVER_JARFILE"
    assert document["scripts"]["installation"]["entrypoint"] == "ash"

    # Import it back as a brand new egg.
    created = admin_api.post("/api/admin/eggs/import", document, format="json")
    assert created.status_code == 201, created.json()
    clone = Egg.objects.get(id=created.json()["id"])
    assert clone.name == egg.name
    assert clone.uuid != egg.uuid
    assert clone.variables.count() == 1
    assert [t.slug for t in clone.tags] == ["minecraft"]

    # Update-import syncs variables destructively.
    document["variables"] = [
        {
            "name": "Other", "description": "", "env_variable": "OTHER",
            "default_value": "", "user_viewable": False, "user_editable": False,
            "rules": "nullable|string",
        }
    ]
    updated = admin_api.post(
        f"/api/admin/eggs/{clone.id}/import", document, format="json"
    )
    assert updated.status_code == 200
    assert list(clone.variables.values_list("env_variable", flat=True)) == ["OTHER"]


def test_egg_import_rejects_bad_version(admin_api):
    response = admin_api.post(
        "/api/admin/eggs/import", {"meta": {"version": "PTDL_v9"}}, format="json"
    )
    assert response.status_code == 400
    assert "meta.version" in str(response.json())


def test_ptdl_v1_import(admin_api):
    response = admin_api.post(
        "/api/admin/eggs/import",
        {
            "meta": {"version": "PTDL_v1"},
            "name": "Legacy", "author": "legacy@example.com",
            "images": ["quay.io/pterodactyl/core:java"],
            "startup": "java -jar server.jar",
            "config": {"files": "{}", "startup": "{}", "logs": "{}", "stop": "stop"},
            "scripts": {"installation": {"script": "#!/bin/ash", "container": "alpine:3.4", "entrypoint": "ash"}},
        },
        format="json",
    )
    assert response.status_code == 201, response.json()
    assert response.json()["docker_images"] == {
        "quay.io/pterodactyl/core:java": "quay.io/pterodactyl/core:java"
    }


# -- Tags -----------------------------------------------------------------------


def test_tag_sync_and_cross_kind_conflict(admin_api, egg, node):
    synced = admin_api.put(
        f"/api/admin/eggs/{egg.id}/tags", {"tags": ["Minecraft", "java"]}, format="json"
    )
    assert synced.status_code == 200
    assert synced.json()["tags"] == ["java", "minecraft"]  # created on the fly

    node_tags = admin_api.put(
        f"/api/admin/nodes/{node.id}/tags", {"tags": ["minecraft"]}, format="json"
    )
    assert node_tags.status_code == 200

    # The same tag cannot also become a deployment reservation on that node.
    conflict = admin_api.put(
        f"/api/admin/nodes/{node.id}/deployment-tags",
        {"tags": ["minecraft"]},
        format="json",
    )
    assert conflict.status_code == 400

    ok = admin_api.put(
        f"/api/admin/nodes/{node.id}/deployment-tags",
        {"tags": ["premium"]},
        format="json",
    )
    assert ok.status_code == 200

    # Stale numeric legacy nest ids are silently dropped.
    dropped = admin_api.put(
        f"/api/admin/eggs/{egg.id}/tags", {"tags": ["minecraft", "999"]}, format="json"
    )
    assert dropped.json()["tags"] == ["minecraft"]


def test_tag_crud(admin_api):
    created = admin_api.post(
        "/api/admin/tags", {"name": "Rust", "slug": "rust", "color": "#ce422b"},
        format="json",
    )
    assert created.status_code == 201
    numeric = admin_api.post(
        "/api/admin/tags", {"name": "Nope", "slug": "123"}, format="json"
    )
    assert numeric.status_code == 400  # numeric slugs reserved


# -- Mounts -----------------------------------------------------------------------


def test_mount_validation_and_attachment(admin_api, egg, node):
    refused = admin_api.post(
        "/api/admin/mounts",
        {"name": "bad", "source": "/etc/pterodactyl/secrets", "target": "/mnt/x"},
        format="json",
    )
    assert refused.status_code == 400

    created = admin_api.post(
        "/api/admin/mounts",
        {"name": "shared", "source": "/srv/shared", "target": "/home/container/shared"},
        format="json",
    )
    assert created.status_code == 201
    mount_id = created.json()["id"]

    attached = admin_api.post(
        f"/api/admin/mounts/{mount_id}/eggs", {"eggs": [egg.id]}, format="json"
    )
    assert attached.status_code == 200
    admin_api.post(f"/api/admin/mounts/{mount_id}/nodes", {"nodes": [node.id]}, format="json")
    mount = Mount.objects.get(id=mount_id)
    assert egg in mount.eggs.all() and node in mount.nodes.all()

    assert admin_api.delete(
        f"/api/admin/mounts/{mount_id}/eggs/{egg.id}"
    ).status_code == 204
    assert mount.eggs.count() == 0


def test_server_mounts(admin_api, server, egg, node):
    mount = Mount.objects.create(
        name="maps", source="/srv/maps", target="/home/container/maps",
        read_only=True, user_mountable=False,
    )
    mount.eggs.add(egg)
    mount.nodes.add(node)

    listed = admin_api.get(f"/api/admin/servers/{server.id}/mounts").json()
    assert listed[0]["mounted"] is False

    assert admin_api.post(
        f"/api/admin/servers/{server.id}/mounts", {"mount_id": mount.id}, format="json"
    ).status_code == 204
    assert mount in server.mounts.all()

    assert admin_api.delete(
        f"/api/admin/servers/{server.id}/mounts/{mount.id}"
    ).status_code == 204


# -- Database hosts ----------------------------------------------------------------


def test_database_host_crud_tests_connection(admin_api, node):
    with mock.patch(
        "panel.api.admin.database_hosts.AdminDatabaseHostViewSet._test_connection"
    ) as test:
        created = admin_api.post(
            "/api/admin/database-hosts",
            {"name": "db01", "host": "10.0.0.5", "port": 3306,
             "username": "root", "password": "secret", "node_id": node.id},
            format="json",
        )
    assert created.status_code == 201, created.json()
    test.assert_called_once()

    from panel.core.models import DatabaseHost

    host = DatabaseHost.objects.get(id=created.json()["id"])
    assert encrypter().decrypt(host.password) == "secret"

    # Updating without a password keeps the stored one.
    with mock.patch(
        "panel.api.admin.database_hosts.AdminDatabaseHostViewSet._test_connection"
    ):
        admin_api.patch(
            f"/api/admin/database-hosts/{host.id}", {"name": "db-renamed"}, format="json"
        )
    host.refresh_from_db()
    assert host.name == "db-renamed"
    assert encrypter().decrypt(host.password) == "secret"


def test_database_host_connection_failure_is_400(admin_api):
    response = admin_api.post(
        "/api/admin/database-hosts",
        {"name": "dead", "host": "203.0.113.1", "port": 3306, "username": "root"},
        format="json",
    )
    assert response.status_code == 400  # connection test fails (no mysqlclient/host)


# -- Settings ---------------------------------------------------------------------


def test_settings_roundtrip(admin_api):
    assert admin_api.put(
        "/api/admin/settings/general",
        {"name": "My Panel", "required_2fa": 1, "user_avatars_enabled": False},
        format="json",
    ).status_code == 204

    assert admin_api.put(
        "/api/admin/settings/mail",
        {"host": "smtp.example.com", "port": 587, "encryption": "tls",
         "username": "mailer", "password": "mail-secret",
         "from_address": "panel@example.com", "from_name": "Panel"},
        format="json",
    ).status_code == 204

    body = admin_api.get("/api/admin/settings").json()
    assert body["general"]["name"] == "My Panel"
    assert body["general"]["required_2fa"] == 1
    assert body["mail"]["host"] == "smtp.example.com"
    assert body["mail"]["password"] == ""  # never returned

    # Encrypted at rest.
    stored = Setting.objects.get(key="settings::mail:mailers:smtp:password").value
    assert stored != "mail-secret"
    assert encrypter().decrypt(stored) == "mail-secret"

    # Advanced validation: enabling client allocations needs a valid range.
    refused = admin_api.put(
        "/api/admin/settings/advanced",
        {"client_allocations_enabled": True}, format="json",
    )
    assert refused.status_code == 400


def test_test_mail_endpoint(admin_api, admin):
    from django.core import mail

    assert admin_api.post("/api/admin/settings/mail/test").status_code == 204
    assert mail.outbox[0].to == [admin.email]


# -- API keys ----------------------------------------------------------------------


def test_admin_api_key_lifecycle(admin_api, admin):
    created = admin_api.post(
        "/api/admin/api-keys",
        {"description": "billing", "r_servers": 3, "r_users": 1},
        format="json",
    )
    assert created.status_code == 201
    body = created.json()
    assert body["secret_token"].startswith("ptla_")
    identifier = body["identifier"]

    key = ApiKey.objects.get(identifier=identifier)
    assert key.key_type == ApiKey.TYPE_APPLICATION
    assert key.r_servers == 3 and key.r_users == 1

    # Update rewrites the ACL wholesale: omitted resources reset to 0.
    admin_api.put(
        f"/api/admin/api-keys/{identifier}", {"r_users": 2}, format="json"
    )
    key.refresh_from_db()
    assert key.r_servers == 0 and key.r_users == 2

    assert admin_api.delete(f"/api/admin/api-keys/{identifier}").status_code == 204


# -- Extras ------------------------------------------------------------------------


def test_disable_user_two_factor(admin_api, user):
    import pyotp

    from panel.services import two_factor

    secret = two_factor.setup(user)["secret"]
    two_factor.toggle(user, pyotp.TOTP(secret).now(), state=True)

    assert admin_api.post(f"/api/admin/users/{user.id}/disable-2fa").status_code == 204
    user.refresh_from_db()
    assert user.use_totp is False and user.totp_secret is None


def test_transfer_endpoint(admin_api, server, db):
    target = Node.objects.create(
        name="target", location=Location.objects.create(short="tgt"),
        fqdn="target.example.test", memory=8192, disk=102400,
        daemon_token_id="target1234567890", daemon_token=encrypter().encrypt("t" * 64),
    )
    allocation = Allocation.objects.create(node=target, ip="192.0.2.70", port=25565)

    # No transfer yet → progress is 204.
    assert admin_api.get(f"/api/admin/servers/{server.id}/transfer").status_code == 204

    with mock.patch("panel.services.transfers.DaemonConnection"):
        response = admin_api.post(
            f"/api/admin/servers/{server.id}/transfer",
            {"node_id": target.id, "allocation_id": allocation.id},
            format="json",
        )
    assert response.status_code == 204

    progress = admin_api.get(f"/api/admin/servers/{server.id}/transfer").json()
    assert progress["new_node"] == target.id
    assert progress["successful"] is None


def test_deploy_token_reuses_key(admin_api, node, admin):
    first = admin_api.post(f"/api/admin/nodes/{node.id}/deploy-token").json()
    second = admin_api.post(f"/api/admin/nodes/{node.id}/deploy-token").json()
    assert first["token"] == second["token"]  # found, not re-created
    assert first["node"] == node.id
    key = ApiKey.objects.get(identifier=first["token"][:16])
    assert key.r_nodes == 3 and key.r_servers == 0


def test_node_utilization(admin_api, node, server):
    body = admin_api.get(f"/api/admin/nodes/{node.id}/utilization").json()
    assert body["memory"]["value"] == 1024
    assert body["memory"]["max"] == 8192
    assert body["memory"]["percent"] == 12.5


def test_admin_activity_feed(admin_api, egg):
    admin_api.put(f"/api/admin/eggs/{egg.id}/tags", {"tags": ["mc"]}, format="json")
    body = admin_api.get("/api/admin/activity").json()
    events = [entry["event"] for entry in body["results"]]
    assert "admin:egg.tags" in events
    assert all(event.startswith("admin:") for event in events)
