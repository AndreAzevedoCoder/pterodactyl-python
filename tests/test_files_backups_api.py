"""Client API: files (mocked Wings), backups, databases, and allocations."""

from unittest import mock

import pytest

pytestmark = pytest.mark.django_db


def test_file_list(api, user, server):
    api.force_authenticate(user)
    files = [
        {
            "name": "server.jar",
            "mode": "-rw-r--r--",
            "mode_bits": "644",
            "size": 1024,
            "file": True,
            "symlink": False,
            "mime": "application/jar",
            "created": "2026-01-01T00:00:00Z",
            "modified": "2026-01-01T00:00:00Z",
        }
    ]
    with mock.patch("panel.api.client.files.FilesClient") as client:
        client.return_value.list_directory.return_value = files
        body = api.get(
            f"/api/client/servers/{server.uuid_short}/files/list?directory=%2F"
        ).json()
    assert body[0]["is_file"] is True
    assert body[0]["mimetype"] == "application/jar"


def test_file_download_returns_signed_url(api, user, server):
    api.force_authenticate(user)
    body = api.get(
        f"/api/client/servers/{server.uuid_short}/files/download?file=%2Fserver.jar"
    ).json()
    assert body["url"].startswith(
        "https://node01.example.test:8080/download/file?token="
    )


def test_file_write_requires_permission(api, server, db):
    from panel.core.models import Subuser, User

    viewer = User.objects.create_user(
        username="eve", email="eve@example.com", password="pw12345678"
    )
    Subuser.objects.create(server=server, user=viewer, permissions=["file.read"])
    api.force_authenticate(viewer)
    response = api.post(
        f"/api/client/servers/{server.uuid_short}/files/write?file=%2Fa.txt",
        data="content",
        content_type="text/plain",
    )
    assert response.status_code == 403


def test_backup_lifecycle(api, user, server):
    server.backup_limit = 2
    server.save()
    api.force_authenticate(user)

    with mock.patch("panel.api.client.backups.BackupsClient") as client:
        created = api.post(
            f"/api/client/servers/{server.uuid_short}/backups",
            {"name": "First"},
            format="json",
        )
    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "First"
    client.return_value.create.assert_called_once()
    backup_uuid = body["uuid"]

    listed = api.get(f"/api/client/servers/{server.uuid_short}/backups").json()
    assert listed["count"] == 1

    locked = api.post(
        f"/api/client/servers/{server.uuid_short}/backups/{backup_uuid}/lock"
    ).json()
    assert locked["is_locked"] is True

    with mock.patch("panel.api.client.backups.BackupsClient"):
        refused = api.delete(
            f"/api/client/servers/{server.uuid_short}/backups/{backup_uuid}"
        )
    assert refused.status_code == 400  # locked backups cannot be deleted

    api.post(f"/api/client/servers/{server.uuid_short}/backups/{backup_uuid}/lock")
    with mock.patch("panel.api.client.backups.BackupsClient"):
        deleted = api.delete(
            f"/api/client/servers/{server.uuid_short}/backups/{backup_uuid}"
        )
    assert deleted.status_code == 204

    # Soft-deleted: gone from the API but still in the table.
    from panel.core.models import Backup

    assert api.get(
        f"/api/client/servers/{server.uuid_short}/backups/{backup_uuid}"
    ).status_code == 404
    assert Backup.objects.filter(uuid=backup_uuid).exists()


def test_backup_limit_zero_rejects_creation(api, user, server):
    api.force_authenticate(user)
    response = api.post(
        f"/api/client/servers/{server.uuid_short}/backups", {}, format="json"
    )
    assert response.status_code == 400


def test_database_lifecycle(api, user, server, node):
    from panel.core.laravel import encrypter
    from panel.core.models import DatabaseHost

    DatabaseHost.objects.create(
        name="db01", host="127.0.0.1", port=3306,
        username="root", password=encrypter().encrypt("hostpw"), node=node,
    )
    server.database_limit = 2
    server.save()
    api.force_authenticate(user)

    with mock.patch("panel.api.client.databases.database_management") as manager:
        manager.generate_password.side_effect = ["abcdef1234", "p" * 24, "r" * 24]
        created = api.post(
            f"/api/client/servers/{server.uuid_short}/databases",
            {"database": "stats", "remote": "%"},
            format="json",
        )
    assert created.status_code == 200
    body = created.json()
    assert body["name"] == f"s{server.id}_stats"
    assert body["host"] == {"address": "127.0.0.1", "port": 3306}
    assert body["password"] == "p" * 24  # revealed on create
    manager.create_database.assert_called_once()

    listed = api.get(f"/api/client/servers/{server.uuid_short}/databases").json()
    assert len(listed) == 1
    assert "password" not in listed[0]  # hidden without view_password context

    with mock.patch("panel.api.client.databases.database_management") as manager:
        manager.generate_password.return_value = "n" * 24
        rotated = api.post(
            f"/api/client/servers/{server.uuid_short}/databases/{body['id']}/rotate-password"
        )
    assert rotated.status_code == 200
    assert rotated.json()["password"] == "n" * 24  # owner holds view_password

    with mock.patch("panel.api.client.databases.database_management") as manager:
        deleted = api.delete(
            f"/api/client/servers/{server.uuid_short}/databases/{body['id']}"
        )
    assert deleted.status_code == 204
    manager.delete_database.assert_called_once()


def test_allocation_management(api, user, server, node):
    from panel.core.models import Allocation

    spare = Allocation.objects.create(node=node, ip="192.0.2.10", port=25570)
    server.allocation_limit = 2
    server.save()
    api.force_authenticate(user)

    created = api.post(f"/api/client/servers/{server.uuid_short}/network/allocations")
    assert created.status_code == 201
    assert created.json()["id"] == spare.id

    noted = api.patch(
        f"/api/client/servers/{server.uuid_short}/network/allocations/{spare.id}",
        {"notes": "Queries"},
        format="json",
    )
    assert noted.json()["notes"] == "Queries"

    primary = api.post(
        f"/api/client/servers/{server.uuid_short}/network/allocations/{spare.id}/primary"
    )
    assert primary.status_code == 200
    server.refresh_from_db()
    assert server.allocation_id == spare.id

    # The (now) primary allocation cannot be deleted.
    refused = api.delete(
        f"/api/client/servers/{server.uuid_short}/network/allocations/{spare.id}"
    )
    assert refused.status_code == 400
