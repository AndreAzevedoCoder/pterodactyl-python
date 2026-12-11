"""Application API: server provisioning, updates, lifecycle, and databases."""

from unittest import mock

import pytest

from panel.core.models import (
    Allocation,
    Egg,
    EggVariable,
    Server,
    ServerVariable,
    Tag,
    Taggable,
)
from panel.services.wings import DaemonConnectionError
from tests.test_application_api import app_api  # noqa: F401  (fixture reuse)

pytestmark = pytest.mark.django_db


@pytest.fixture
def spare_allocation(node):
    return Allocation.objects.create(node=node, ip="192.0.2.20", port=27015)


def _create_payload(user, egg, allocation):
    return {
        "name": "Provisioned",
        "user": user.id,
        "egg": egg.id,
        "docker_image": "ghcr.io/pterodactyl/yolks:java_21",
        "startup": "java -jar {{SERVER_JARFILE}}",
        "environment": {"SERVER_JARFILE": "paper.jar"},
        "limits": {"memory": 512, "swap": 0, "disk": 1024, "io": 500, "cpu": 0},
        "feature_limits": {"databases": 1, "allocations": 1, "backups": 2},
        "allocation": {"default": allocation.id},
        "start_on_completion": True,
    }


@pytest.fixture
def jar_variable(egg):
    return EggVariable.objects.create(
        egg=egg, name="Jar", description="", env_variable="SERVER_JARFILE",
        default_value="server.jar", user_viewable=True, user_editable=True,
        rules="required|regex:/^([\\w\\d._-]+)(\\.jar)$/",
    )


def test_create_server(app_api, user, egg, spare_allocation, jar_variable):
    with mock.patch("panel.services.server_creation.ServerClient") as client:
        response = app_api.post(
            "/api/application/servers",
            _create_payload(user, egg, spare_allocation),
            format="json",
        )
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["status"] == "installing"
    assert body["container"]["environment"]["SERVER_JARFILE"] == "paper.jar"
    client.return_value.create.assert_called_once_with(True)

    server = Server.objects.get(id=body["id"])
    assert server.allocation_id == spare_allocation.id
    spare_allocation.refresh_from_db()
    assert spare_allocation.server_id == server.id
    assert ServerVariable.objects.filter(server=server).count() == 1


def test_create_validates_egg_variable_rules(app_api, user, egg, spare_allocation, jar_variable):
    payload = _create_payload(user, egg, spare_allocation)
    payload["environment"] = {"SERVER_JARFILE": "malware.exe"}
    response = app_api.post("/api/application/servers", payload, format="json")
    assert response.status_code == 400
    assert "environment.SERVER_JARFILE" in response.json()


def test_create_rolls_back_on_daemon_failure(app_api, user, egg, spare_allocation):
    with mock.patch("panel.services.server_creation.ServerClient") as client:
        client.return_value.create.side_effect = DaemonConnectionError("down", 504)
        with mock.patch("panel.services.server_management.ServerClient"):
            response = app_api.post(
                "/api/application/servers",
                _create_payload(user, egg, spare_allocation),
                format="json",
            )
    assert response.status_code == 504
    assert Server.objects.filter(name="Provisioned").count() == 0
    spare_allocation.refresh_from_db()
    assert spare_allocation.server_id is None  # fully rolled back


def test_create_with_deployment(app_api, user, egg, node, db):
    Allocation.objects.create(node=node, ip="192.0.2.30", port=25600)
    payload = _create_payload(user, egg, mock.Mock(id=0))
    del payload["allocation"]
    payload["deploy"] = {"locations": [], "dedicated_ip": False, "port_range": ["25600"], "tags": []}

    with mock.patch("panel.services.server_creation.ServerClient"):
        response = app_api.post("/api/application/servers", payload, format="json")
    assert response.status_code == 201, response.json()
    server = Server.objects.get(id=response.json()["id"])
    assert server.allocation.port == 25600
    assert server.node_id == node.id


def test_deployment_respects_reservations(app_api, user, egg, node, db):
    Allocation.objects.create(node=node, ip="192.0.2.31", port=25601)
    tag = Tag.objects.create(name="Reserved", slug="reserved")
    Taggable.objects.create(
        tag=tag, kind="deployment", taggable_type="node", taggable_id=node.id
    )

    payload = _create_payload(user, egg, mock.Mock(id=0))
    del payload["allocation"]
    payload["deploy"] = {"locations": [], "dedicated_ip": False, "port_range": [], "tags": []}

    # The node is reserved; a deploy that doesn't name the tag cannot land.
    response = app_api.post("/api/application/servers", payload, format="json")
    assert response.status_code == 400

    payload["deploy"]["tags"] = ["reserved"]
    with mock.patch("panel.services.server_creation.ServerClient"):
        assert app_api.post(
            "/api/application/servers", payload, format="json"
        ).status_code == 201


def test_deployment_respects_overallocation_limits(app_api, user, egg, node, server, db):
    # Node: 8192 MiB total, 0% overallocate, 1024 used by the fixture server.
    Allocation.objects.create(node=node, ip="192.0.2.32", port=25602)
    payload = _create_payload(user, egg, mock.Mock(id=0))
    del payload["allocation"]
    payload["limits"]["memory"] = 8000  # 1024 + 8000 > 8192
    payload["deploy"] = {"locations": [], "dedicated_ip": False, "port_range": [], "tags": []}
    assert app_api.post("/api/application/servers", payload, format="json").status_code == 400

    payload["limits"]["memory"] = 4096
    with mock.patch("panel.services.server_creation.ServerClient"):
        assert app_api.post(
            "/api/application/servers", payload, format="json"
        ).status_code == 201


def test_update_details(app_api, server, admin):
    response = app_api.patch(
        f"/api/application/servers/{server.id}/details",
        {"name": "Renamed", "user": admin.id, "external_id": "bill-7"},
        format="json",
    )
    assert response.status_code == 200
    server.refresh_from_db()
    assert server.name == "Renamed"
    assert server.owner_id == admin.id
    assert server.external_id == "bill-7"


def test_update_build_and_allocations(app_api, server, node):
    extra = Allocation.objects.create(node=node, ip="192.0.2.10", port=25570)
    with mock.patch("panel.api.application.servers.ServerClient"):
        response = app_api.patch(
            f"/api/application/servers/{server.id}/build",
            {
                "limits": {"memory": 2048},
                "feature_limits": {"databases": 3, "allocations": 2, "backups": 1},
                "add_allocations": [extra.id],
            },
            format="json",
        )
    assert response.status_code == 200
    server.refresh_from_db()
    assert server.memory == 2048
    assert server.database_limit == 3
    assert extra in server.allocations.all()

    # Removing the default without a fallback fails cleanly.
    with mock.patch("panel.api.application.servers.ServerClient"):
        refused = app_api.patch(
            f"/api/application/servers/{server.id}/build",
            {"remove_allocations": [server.allocation_id]},
            format="json",
        )
    assert refused.status_code == 400


def test_build_update_survives_daemon_outage(app_api, server):
    with mock.patch("panel.api.application.servers.ServerClient") as client:
        client.return_value.sync.side_effect = DaemonConnectionError("down", 504)
        response = app_api.patch(
            f"/api/application/servers/{server.id}/build",
            {"limits": {"memory": 4096}},
            format="json",
        )
    assert response.status_code == 200  # change kept, failure only logged
    server.refresh_from_db()
    assert server.memory == 4096


def test_update_startup_with_egg_change(app_api, server, egg, db):
    EggVariable.objects.create(
        egg=egg, name="Jar", description="", env_variable="SERVER_JARFILE",
        default_value="server.jar", user_viewable=True, user_editable=True,
        rules="required|string",
    )
    ServerVariable.objects.create(
        server=server, variable=egg.variables.first(), variable_value="paper.jar"
    )

    new_egg = Egg.objects.create(
        author="a@b.c", name="Forge",
        startup="java -jar forge.jar",
        docker_images={"Java": "ghcr.io/yolks:java_17"},
    )
    EggVariable.objects.create(
        egg=new_egg, name="Jar", description="", env_variable="SERVER_JARFILE",
        default_value="forge.jar", user_viewable=True, user_editable=True,
        rules="required|string",
    )

    response = app_api.patch(
        f"/api/application/servers/{server.id}/startup",
        {
            "startup": "java -jar custom.jar",
            "egg": new_egg.id,
            "image": "ghcr.io/yolks:java_17",
            "environment": {},
            "skip_scripts": False,
        },
        format="json",
    )
    assert response.status_code == 200, response.json()
    server.refresh_from_db()
    assert server.egg_id == new_egg.id
    assert server.startup == "java -jar custom.jar"  # request wins over egg default
    # The old value carried over because it passes the new egg's rules.
    carried = ServerVariable.objects.get(server=server)
    assert carried.variable.egg_id == new_egg.id
    assert carried.variable_value == "paper.jar"


def test_suspension_reverts_on_daemon_failure(app_api, server):
    with mock.patch("panel.api.application.servers.ServerClient") as client:
        client.return_value.sync.side_effect = DaemonConnectionError("down", 504)
        response = app_api.post(f"/api/application/servers/{server.id}/suspend")
    assert response.status_code == 504
    server.refresh_from_db()
    assert server.status is None  # reverted: panel must not drift from Wings

    with mock.patch("panel.api.application.servers.ServerClient"):
        assert app_api.post(
            f"/api/application/servers/{server.id}/suspend"
        ).status_code == 204
    server.refresh_from_db()
    assert server.is_suspended()

    # Idempotent re-suspend is a no-op 204 without a daemon call.
    assert app_api.post(f"/api/application/servers/{server.id}/suspend").status_code == 204


def test_reinstall_rolls_back_on_daemon_failure(app_api, server):
    with mock.patch("panel.api.application.servers.ServerClient") as client:
        client.return_value.reinstall.side_effect = DaemonConnectionError("down", 504)
        response = app_api.post(f"/api/application/servers/{server.id}/reinstall")
    assert response.status_code == 504
    server.refresh_from_db()
    assert server.status is None  # transaction rolled the status back


def test_delete_tolerates_daemon_404_and_force(app_api, server):
    server_id = server.id
    with mock.patch("panel.services.server_management.ServerClient") as client:
        client.return_value.delete.side_effect = DaemonConnectionError("gone", 404)
        response = app_api.delete(f"/api/application/servers/{server_id}")
    assert response.status_code == 204
    assert not Server.objects.filter(id=server_id).exists()


def test_delete_fails_without_force_on_daemon_outage(app_api, server):
    with mock.patch("panel.services.server_management.ServerClient") as client:
        client.return_value.delete.side_effect = DaemonConnectionError("down", 504)
        assert app_api.delete(f"/api/application/servers/{server.id}").status_code == 504
        assert Server.objects.filter(id=server.id).exists()

        # Force mode powers through.
        assert app_api.delete(
            f"/api/application/servers/{server.id}/force"
        ).status_code == 204
    assert not Server.objects.filter(id=server.id).exists()


def test_admin_database_lifecycle(app_api, server, node):
    from panel.core.laravel import encrypter
    from panel.core.models import DatabaseHost

    host = DatabaseHost.objects.create(
        name="db01", host="127.0.0.1", port=3306,
        username="root", password=encrypter().encrypt("pw"), node=node,
    )
    server.database_limit = 1
    server.save()

    with mock.patch("panel.api.application.databases.database_management") as manager:
        manager.generate_password.side_effect = ["abcdefghij", "p" * 24]
        created = app_api.post(
            f"/api/application/servers/{server.id}/databases",
            {"database": "stats", "host": host.id},
            format="json",
        )
    assert created.status_code == 201, created.json()
    body = created.json()
    assert body["name"] == f"s{server.id}_stats"
    assert body["password"] == "p" * 24
    database_id = body["id"]

    listed = app_api.get(f"/api/application/servers/{server.id}/databases").json()
    assert len(listed) == 1 and "password" not in listed[0]

    with mock.patch("panel.api.application.databases.database_management") as manager:
        manager.generate_password.return_value = "n" * 24
        assert app_api.post(
            f"/api/application/servers/{server.id}/databases/{database_id}/reset-password"
        ).status_code == 204
        assert app_api.delete(
            f"/api/application/servers/{server.id}/databases/{database_id}"
        ).status_code == 204


def test_eggs_and_tags_endpoints(app_api, egg):
    tag = Tag.objects.create(name="Minecraft", slug="minecraft", legacy_nest_id=1)
    Taggable.objects.create(
        tag=tag, kind="egg", taggable_type="egg", taggable_id=egg.id
    )

    eggs = app_api.get("/api/application/eggs").json()["results"]
    assert eggs[0]["name"] == "Paper"
    assert eggs[0]["tags"] == ["minecraft"]
    assert eggs[0]["docker_image"] == "ghcr.io/pterodactyl/yolks:java_21"

    filtered = app_api.get("/api/application/eggs?tag=minecraft").json()["results"]
    assert len(filtered) == 1

    tags = app_api.get("/api/application/tags?legacy_nest_id=1").json()["results"]
    assert tags[0]["slug"] == "minecraft"
