"""Client API: server list, detail, websocket, power, subusers, schedules."""

from unittest import mock

import jwt as pyjwt
import pytest

from panel.core.models import Subuser, User

pytestmark = pytest.mark.django_db


def test_server_list_pagination_and_shape(api, user, server):
    api.force_authenticate(user)
    body = api.get("/api/client/servers").json()
    assert body["count"] == 1
    assert body["next"] is None and body["previous"] is None

    item = body["results"][0]
    assert item["identifier"] == "d3aac109"
    assert item["uuid"] == server.uuid
    assert item["is_owner"] is True
    assert item["sftp_details"] == {"ip": "node01.example.test", "port": 2022}
    assert item["limits"]["memory"] == 1024
    assert item["feature_limits"] == {"databases": 0, "allocations": None, "backups": 0}
    assert "{{SERVER_MEMORY}}" not in item["invocation"]
    assert "1024" in item["invocation"]

    allocations = item["allocations"]
    assert allocations[0]["is_default"] is True
    assert allocations[0]["port"] == 25565
    assert item["egg"] == {"uuid": server.egg.uuid, "name": "Paper"}


def test_server_list_excludes_other_users(api, server, db):
    other = User.objects.create_user(
        username="bob", email="bob@example.com", password="pw12345678"
    )
    api.force_authenticate(other)
    assert api.get("/api/client/servers").json()["count"] == 0
    # The detail 404s rather than 403s, hiding the server's existence.
    assert api.get(f"/api/client/servers/{server.uuid_short}").status_code == 404


def test_admin_type_filters(api, admin, server):
    api.force_authenticate(admin)
    assert api.get("/api/client/servers?type=admin").json()["count"] == 1
    assert api.get("/api/client/servers?type=admin-all").json()["count"] == 1
    assert api.get("/api/client/servers?type=owner").json()["count"] == 0
    assert api.get("/api/client/servers?type=bogus").status_code == 400


def test_server_list_search(api, user, server):
    api.force_authenticate(user)
    assert api.get("/api/client/servers?search=Survival").json()["count"] == 1
    assert api.get("/api/client/servers?search=d3aac109").json()["count"] == 1
    assert api.get("/api/client/servers?search=nomatch").json()["count"] == 0


def test_server_detail_includes_permissions(api, user, server):
    api.force_authenticate(user)
    body = api.get(f"/api/client/servers/{server.uuid_short}").json()
    assert body["user_permissions"] == ["*"]
    assert body["is_owner"] is True


def test_permission_catalog(api, user):
    api.force_authenticate(user)
    groups = api.get("/api/client/permissions").json()["permissions"]
    assert "control" in groups
    assert groups["control"]["keys"]["start"].startswith("Allows a user to start")


def test_websocket_token(api, user, server):
    api.force_authenticate(user)
    body = api.get(f"/api/client/servers/{server.uuid_short}/websocket").json()
    assert body["socket"] == (
        f"wss://node01.example.test:8080/api/servers/{server.uuid}/ws"
    )

    decoded = pyjwt.decode(
        body["token"],
        "x" * 64,
        algorithms=["HS256"],
        audience="https://node01.example.test:8080",
        options={"verify_iss": False},
    )
    assert decoded["server_uuid"] == server.uuid
    assert decoded["permissions"] == ["*"]
    assert decoded["user_uuid"] == user.uuid
    assert decoded["scope"] == "websocket"
    assert isinstance(decoded["iat"], int)
    header = pyjwt.get_unverified_header(body["token"])
    assert len(header["jti"]) == 64


def test_subuser_websocket_requires_permission(api, server, db):
    subuser_account = User.objects.create_user(
        username="carol", email="carol@example.com", password="pw12345678"
    )
    Subuser.objects.create(
        server=server, user=subuser_account, permissions=["control.start"]
    )
    api.force_authenticate(subuser_account)
    response = api.get(f"/api/client/servers/{server.uuid_short}/websocket")
    assert response.status_code == 403


def test_power_calls_daemon(api, user, server):
    api.force_authenticate(user)
    with mock.patch("panel.api.client.servers.ServerClient") as client:
        response = api.post(
            f"/api/client/servers/{server.uuid_short}/power",
            {"signal": "start"},
            format="json",
        )
    assert response.status_code == 204
    client.return_value.power.assert_called_once_with("start")


def test_power_rejects_invalid_signal(api, user, server):
    api.force_authenticate(user)
    response = api.post(
        f"/api/client/servers/{server.uuid_short}/power",
        {"signal": "explode"},
        format="json",
    )
    assert response.status_code == 400
    assert "signal" in response.json()


def test_power_denied_without_permission(api, server, db):
    viewer = User.objects.create_user(
        username="dave", email="dave@example.com", password="pw12345678"
    )
    Subuser.objects.create(server=server, user=viewer, permissions=["control.stop"])
    api.force_authenticate(viewer)
    response = api.post(
        f"/api/client/servers/{server.uuid_short}/power",
        {"signal": "start"},
        format="json",
    )
    assert response.status_code == 403


def test_suspended_server_blocks_power(api, user, server):
    server.status = server.STATUS_SUSPENDED
    server.save()
    api.force_authenticate(user)
    response = api.post(
        f"/api/client/servers/{server.uuid_short}/power",
        {"signal": "start"},
        format="json",
    )
    assert response.status_code == 409
    assert "suspended" in response.json()["detail"]


def test_resources_endpoint_maps_daemon_payload(api, user, server):
    api.force_authenticate(user)
    payload = {
        "state": "running",
        "utilization": {
            "memory_bytes": 1000,
            "cpu_absolute": 1.5,
            "disk_bytes": 2000,
            "uptime": 30,
            "network": {"rx_bytes": 1, "tx_bytes": 2},
        },
    }
    with mock.patch("panel.api.client.servers.ServerClient") as client:
        client.return_value.details.return_value = payload
        body = api.get(f"/api/client/servers/{server.uuid_short}/resources").json()
    assert body["current_state"] == "running"
    assert body["resources"]["network_rx_bytes"] == 1


def test_schedule_crud(api, user, server):
    api.force_authenticate(user)
    created = api.post(
        f"/api/client/servers/{server.uuid_short}/schedules",
        {"name": "Nightly", "minute": "0", "hour": "4"},
        format="json",
    )
    assert created.status_code == 201
    body = created.json()
    assert body["cron"] == {
        "minute": "0",
        "hour": "4",
        "day_of_month": "*",
        "month": "*",
        "day_of_week": "*",
    }
    assert body["next_run_at"] is not None
    schedule_id = body["id"]

    bad_cron = api.post(
        f"/api/client/servers/{server.uuid_short}/schedules",
        {"name": "Broken", "minute": "nonsense !!"},
        format="json",
    )
    assert bad_cron.status_code == 400

    task = api.post(
        f"/api/client/servers/{server.uuid_short}/schedules/{schedule_id}/tasks",
        {"action": "power", "payload": "restart"},
        format="json",
    )
    assert task.status_code == 201
    assert task.json()["sequence_id"] == 1

    detail = api.get(
        f"/api/client/servers/{server.uuid_short}/schedules/{schedule_id}"
    ).json()
    assert len(detail["tasks"]) == 1

    assert api.delete(
        f"/api/client/servers/{server.uuid_short}/schedules/{schedule_id}"
    ).status_code == 204


def test_subuser_crud_and_permission_escalation_guard(api, user, server, db):
    api.force_authenticate(user)
    created = api.post(
        f"/api/client/servers/{server.uuid_short}/users",
        {"email": "newsub@example.com", "permissions": ["control.start"]},
        format="json",
    )
    assert created.status_code == 201
    body = created.json()
    assert body["permissions"] == ["control.start", "websocket.connect"]
    assert body["user"]["email"] == "newsub@example.com"

    # A subuser with only user-management permissions cannot grant what they
    # do not hold.
    limited = User.objects.get(email="newsub@example.com")
    Subuser.objects.filter(user=limited).update(
        permissions=["user.create", "user.read", "websocket.connect"]
    )
    api.force_authenticate(limited)
    escalation = api.post(
        f"/api/client/servers/{server.uuid_short}/users",
        {"email": "evil@example.com", "permissions": ["control.console"]},
        format="json",
    )
    assert escalation.status_code == 403


def test_startup_endpoints(api, user, server, egg, db):
    from panel.core.models import EggVariable

    EggVariable.objects.create(
        egg=egg,
        name="Server Jar File",
        description="The jar to run.",
        env_variable="SERVER_JARFILE",
        default_value="server.jar",
        user_viewable=True,
        user_editable=True,
        rules="required|string",
    )
    api.force_authenticate(user)

    listing = api.get(f"/api/client/servers/{server.uuid_short}/startup").json()
    assert listing["raw_startup_command"] == server.startup
    assert listing["variables"][0]["server_value"] is None

    updated = api.put(
        f"/api/client/servers/{server.uuid_short}/startup/variable",
        {"key": "SERVER_JARFILE", "value": "paper.jar"},
        format="json",
    )
    assert updated.status_code == 200
    assert updated.json()["variable"]["server_value"] == "paper.jar"
    assert "paper.jar" in updated.json()["startup_command"]


def test_hidden_variables_never_serialize(api, user, server, egg, db):
    from panel.core.models import EggVariable

    EggVariable.objects.create(
        egg=egg,
        name="Secret",
        description="Internal.",
        env_variable="SECRET_TOKEN",
        default_value="xyz",
        user_viewable=False,
        user_editable=False,
    )
    api.force_authenticate(user)
    listing = api.get(f"/api/client/servers/{server.uuid_short}/startup").json()
    env_variables = [v["env_variable"] for v in listing["variables"]]
    assert "SECRET_TOKEN" not in env_variables


def test_rename_and_docker_image(api, user, server):
    api.force_authenticate(user)
    renamed = api.post(
        f"/api/client/servers/{server.uuid_short}/settings/rename",
        {"name": "Creative"},
        format="json",
    )
    assert renamed.status_code == 204
    server.refresh_from_db()
    assert server.name == "Creative"

    rejected = api.put(
        f"/api/client/servers/{server.uuid_short}/settings/docker-image",
        {"docker_image": "ghcr.io/evil/image:latest"},
        format="json",
    )
    assert rejected.status_code == 400
