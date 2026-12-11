"""Application API: authentication gate, users, locations, nodes, allocations."""

import pytest

from panel.core.laravel import encrypter
from panel.core.models import Allocation, ApiKey, Location

pytestmark = pytest.mark.django_db


FULL_ACL = {f"r_{r}": 3 for r in (
    "servers", "nodes", "allocations", "users",
    "locations", "eggs", "database_hosts", "server_databases",
)}


def make_application_key(api, owner, **acl):
    secret = "s" * 32
    key = ApiKey.objects.create(
        user=owner,
        key_type=ApiKey.TYPE_APPLICATION,
        identifier=ApiKey.generate_identifier(ApiKey.TYPE_APPLICATION),
        token=encrypter().encrypt(secret),
        **acl,
    )
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {key.identifier}{secret}")
    return key


@pytest.fixture
def app_api(api, admin):
    """API client with a full-ACL application (`ptla_`) key."""
    make_application_key(api, admin, **FULL_ACL)
    return api


def test_requires_root_admin(api, user):
    api.force_authenticate(user)
    assert api.get("/api/application/users").status_code == 403


def test_root_admin_account_key_bypasses_acl(api, admin):
    secret = "c" * 32
    key = ApiKey.objects.create(
        user=admin,
        key_type=ApiKey.TYPE_ACCOUNT,
        identifier=ApiKey.generate_identifier(ApiKey.TYPE_ACCOUNT),
        token=encrypter().encrypt(secret),
    )
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {key.identifier}{secret}")
    assert api.get("/api/application/users").status_code == 200


def test_application_key_rejected_by_non_admin_owner(api, user):
    make_application_key(api, user, **FULL_ACL)  # owner is not a root admin
    assert api.get("/api/application/users").status_code == 403


def test_application_key_acl_gates_resources(api, admin):
    make_application_key(api, admin, r_users=1)  # READ only, nothing else
    assert api.get("/api/application/users").status_code == 200
    assert api.post(
        "/api/application/users",
        {"username": "nope", "email": "nope@example.com"},
        format="json",
    ).status_code == 403
    assert api.get("/api/application/locations").status_code == 403


def test_scoped_key_cannot_manage_administrators(api, admin):
    make_application_key(api, admin, r_users=3)  # users WRITE, nothing else
    response = api.post(
        "/api/application/users",
        {"username": "newadmin", "email": "newadmin@example.com", "root_admin": True},
        format="json",
    )
    assert response.status_code == 403
    # A non-admin user is still fine.
    assert api.post(
        "/api/application/users",
        {"username": "pleb", "email": "pleb@example.com"},
        format="json",
    ).status_code == 201


def test_user_crud(app_api):
    created = app_api.post(
        "/api/application/users",
        {
            "username": "Griefer99",
            "email": "Griefer@Example.com",
            "external_id": "billing-42",
        },
        format="json",
    )
    assert created.status_code == 201
    body = created.json()
    assert body["username"] == "griefer99"  # folded
    assert body["email"] == "griefer@example.com"
    user_id = body["id"]

    # Password was generated; the user exists and can be looked up externally.
    external = app_api.get("/api/application/users/external/billing-42").json()
    assert external["id"] == user_id

    updated = app_api.patch(
        f"/api/application/users/{user_id}", {"root_admin": True}, format="json"
    )
    assert updated.json()["root_admin"] is True

    assert app_api.delete(f"/api/application/users/{user_id}").status_code == 204


def test_cannot_delete_user_with_servers(app_api, server):
    response = app_api.delete(f"/api/application/users/{server.owner_id}")
    assert response.status_code == 400
    assert "servers" in response.json()["detail"]


def test_cannot_delete_self(app_api, admin):
    assert app_api.delete(f"/api/application/users/{admin.id}").status_code == 400


def test_duplicate_email_rejected(app_api, user):
    response = app_api.post(
        "/api/application/users",
        {"username": "other", "email": "ALICE@example.com"},
        format="json",
    )
    assert response.status_code == 400
    assert "email" in response.json()


def test_location_crud_and_delete_constraint(app_api, node):
    created = app_api.post(
        "/api/application/locations", {"short": "eu", "long": "Europe"}, format="json"
    )
    assert created.status_code == 201

    # The node fixture's location cannot be deleted while the node exists.
    refused = app_api.delete(f"/api/application/locations/{node.location_id}")
    assert refused.status_code == 400

    assert app_api.delete(
        f"/api/application/locations/{created.json()['id']}"
    ).status_code == 204


def test_node_create_generates_daemon_token(app_api):
    location = Location.objects.create(short="us-east")
    created = app_api.post(
        "/api/application/nodes",
        {
            "name": "node02",
            "location_id": location.id,
            "fqdn": "node02.example.test",
            "scheme": "https",
            "memory": 16384,
            "disk": 204800,
        },
        format="json",
    )
    assert created.status_code == 201
    body = created.json()
    assert "daemon_token" not in body  # never serialized

    from panel.core.models import Node

    node = Node.objects.get(id=body["id"])
    assert len(node.daemon_token_id) == 16
    assert encrypter().decrypt(node.daemon_token)  # decryptable


def test_node_configuration_blob(app_api, node):
    body = app_api.get(f"/api/application/nodes/{node.id}/configuration").json()
    assert body["uuid"] == node.uuid
    assert body["token_id"] == node.daemon_token_id
    assert body["token"] == "x" * 64
    assert body["api"]["port"] == 8080
    assert body["api"]["ssl"]["enabled"] is True
    assert body["system"]["sftp"]["bind_port"] == 2022


def test_allocation_bulk_create_with_ranges(app_api, node):
    created = app_api.post(
        f"/api/application/nodes/{node.id}/allocations",
        {"ip": "192.0.2.50", "ports": ["25565", "25570-25572"]},
        format="json",
    )
    assert created.status_code == 201
    ports = sorted(a["port"] for a in created.json())
    assert ports == [25565, 25570, 25571, 25572]

    # Re-posting the same ports is idempotent (duplicates skipped).
    again = app_api.post(
        f"/api/application/nodes/{node.id}/allocations",
        {"ip": "192.0.2.50", "ports": ["25565-25572"]},
        format="json",
    )
    created_ports = {a["port"] for a in again.json()}
    assert 25565 not in created_ports

    invalid = app_api.post(
        f"/api/application/nodes/{node.id}/allocations",
        {"ip": "192.0.2.50", "ports": ["80"]},
        format="json",
    )
    assert invalid.status_code == 400


def test_assigned_allocation_cannot_be_deleted(app_api, server, node):
    allocation = server.allocation
    refused = app_api.delete(
        f"/api/application/nodes/{node.id}/allocations/{allocation.id}"
    )
    assert refused.status_code == 400

    spare = Allocation.objects.create(node=node, ip="192.0.2.99", port=26000)
    assert app_api.delete(
        f"/api/application/nodes/{node.id}/allocations/{spare.id}"
    ).status_code == 204
