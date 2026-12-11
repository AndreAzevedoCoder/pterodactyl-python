"""
The legacy importer, exercised against a stand-in "legacy" database carrying
the MySQL-era schema quirks: legacy column spellings (uuidShort,
daemonListen), zero dates, tinyint booleans, and JSON stored in text columns.
"""

import pytest
from django.core.management import CommandError, call_command
from django.db import connections

from panel.core.laravel import encrypter
from panel.core.models import Allocation, Egg, Node, Server, Subuser, User

pytestmark = pytest.mark.django_db(databases=["default", "legacy"])

LEGACY_SCHEMA = [
    """CREATE TABLE users (
        id INT, external_id TEXT, uuid TEXT, username TEXT, email TEXT,
        name_first TEXT, name_last TEXT, password TEXT, remember_token TEXT,
        language TEXT, root_admin INT, use_totp INT, totp_secret TEXT,
        totp_authenticated_at TEXT, gravatar INT, created_at TEXT, updated_at TEXT
    )""",
    "CREATE TABLE locations (id INT, short TEXT, long TEXT, created_at TEXT, updated_at TEXT)",
    """CREATE TABLE nodes (
        id INT, uuid TEXT, public INT, name TEXT, description TEXT,
        location_id INT, fqdn TEXT, scheme TEXT, behind_proxy INT,
        maintenance_mode INT, memory INT, memory_overallocate INT, disk INT,
        disk_overallocate INT, upload_size INT, daemon_token_id TEXT,
        daemon_token TEXT, daemonListen INT, daemonSFTP INT, daemonBase TEXT,
        created_at TEXT, updated_at TEXT
    )""",
    """CREATE TABLE eggs (
        id INT, uuid TEXT, nest_id INT, author TEXT, name TEXT, description TEXT,
        features TEXT, docker_images TEXT, file_denylist TEXT, update_url TEXT,
        config_files TEXT, config_startup TEXT, config_logs TEXT, config_stop TEXT,
        config_from INT, startup TEXT, script_container TEXT, copy_script_from INT,
        script_entry TEXT, script_is_privileged INT, script_install TEXT,
        force_outgoing_ip INT, created_at TEXT, updated_at TEXT
    )""",
    """CREATE TABLE allocations (
        id INT, node_id INT, ip TEXT, ip_alias TEXT, port INT, server_id INT,
        notes TEXT, created_at TEXT, updated_at TEXT
    )""",
    """CREATE TABLE servers (
        id INT, external_id TEXT, uuid TEXT, uuidShort TEXT, node_id INT,
        name TEXT, description TEXT, status TEXT, skip_scripts INT, owner_id INT,
        memory INT, swap INT, disk INT, io INT, cpu INT, threads TEXT,
        oom_disabled INT, allocation_id INT, nest_id INT, egg_id INT,
        startup TEXT, image TEXT, allocation_limit INT, database_limit INT,
        backup_limit INT, created_at TEXT, updated_at TEXT, installed_at TEXT
    )""",
    """CREATE TABLE subusers (
        id INT, user_id INT, server_id INT, permissions TEXT,
        created_at TEXT, updated_at TEXT
    )""",
]


LEGACY_TABLES = ["users", "locations", "nodes", "eggs", "allocations", "servers", "subusers"]


@pytest.fixture
def legacy(db):
    connection = connections["legacy"]
    with connection.cursor() as cursor:
        for table in LEGACY_TABLES:
            cursor.execute(f"DROP TABLE IF EXISTS {table}")
        for ddl in LEGACY_SCHEMA:
            cursor.execute(ddl)
    yield connection


def _seed(connection, table, rows):
    with connection.cursor() as cursor:
        for row in rows:
            placeholders = ", ".join(["%s"] * len(row))
            columns = ", ".join(row)
            cursor.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
                list(row.values()),
            )


def test_import_legacy_handles_mysqlisms(legacy):
    token = encrypter().encrypt("t" * 64)
    _seed(legacy, "users", [{
        "id": 7, "uuid": "d1d97a2e-cbf0-4b26-9e29-3c132c2b4c35",
        "username": "Alice", "email": "Alice@Example.com",  # MySQL-era casing
        "password": "$2y$10$abcdefghijklmnopqrstuv",
        "language": "en", "root_admin": 1, "use_totp": 0, "gravatar": 1,
        "created_at": "2020-05-01 10:00:00",
        "updated_at": "0000-00-00 00:00:00",  # MySQL zero date
    }])
    _seed(legacy, "locations", [{"id": 1, "short": "us", "long": "US East"}])
    _seed(legacy, "nodes", [{
        "id": 3, "uuid": "9e42b1ff-66ad-4e5f-b0d2-cd1a9d4a5c10", "public": 1,
        "name": "node01", "location_id": 1, "fqdn": "n1.example.test",
        "scheme": "https", "behind_proxy": 0, "maintenance_mode": 0,
        "memory": 8192, "memory_overallocate": 0, "disk": 102400,
        "disk_overallocate": 0, "upload_size": 100,
        "daemon_token_id": "abcdefgh12345678", "daemon_token": token,
        "daemonListen": 8080, "daemonSFTP": 2022, "daemonBase": "/var/lib/ptero",
    }])
    _seed(legacy, "eggs", [
        {
            "id": 1, "uuid": "f6b6a9a0-aaaa-bbbb-cccc-111111111111", "nest_id": 1,
            "author": "a@b.c", "name": "Base", "script_container": "alpine:3.4",
            "script_entry": "ash", "script_is_privileged": 1, "force_outgoing_ip": 0,
            "docker_images": '{"Java": "ghcr.io/x/java"}',  # JSON in longtext
        },
        {
            "id": 2, "uuid": "f6b6a9a0-aaaa-bbbb-cccc-222222222222", "nest_id": 1,
            "author": "a@b.c", "name": "Paper", "config_from": 1,  # self FK
            "script_container": "alpine:3.4", "script_entry": "ash",
            "script_is_privileged": 1, "force_outgoing_ip": 0,
        },
    ])
    _seed(legacy, "allocations", [{
        "id": 10, "node_id": 3, "ip": "192.0.2.1", "port": 25565, "server_id": 20,
    }])
    _seed(legacy, "servers", [{
        "id": 20, "uuid": "77e5a9ae-0a8e-4a7e-9a44-ad7cecf15e35",
        "uuidShort": "77e5a9ae", "node_id": 3, "name": "SMP", "description": "",
        "status": None, "skip_scripts": 0, "owner_id": 7, "memory": 1024,
        "swap": 0, "disk": 10240, "io": 500, "cpu": 100, "oom_disabled": 1,
        "allocation_id": 10, "nest_id": 1, "egg_id": 2,
        "startup": "java -jar server.jar", "image": "ghcr.io/x/java",
        "database_limit": 0, "backup_limit": 0,
    }])
    _seed(legacy, "subusers", [{
        "id": 1, "user_id": 7, "server_id": 20,
        "permissions": '["control.start", "websocket.connect"]',
    }])

    call_command("import_legacy")

    user = User.objects.get(id=7)
    assert user.username == "alice"  # folded
    assert user.email == "alice@example.com"
    assert user.root_admin is True  # tinyint → bool
    assert user.updated_at is None  # zero date → NULL
    assert user.created_at is not None and user.created_at.tzinfo is not None

    node = Node.objects.get(id=3)
    assert node.daemon_listen == 8080  # daemonListen → daemon_listen
    assert encrypter().decrypt(node.daemon_token) == "t" * 64

    egg = Egg.objects.get(id=1)
    assert egg.docker_images == {"Java": "ghcr.io/x/java"}  # text → json
    assert Egg.objects.get(id=2).config_from_id == 1  # self-FK second pass

    server = Server.objects.get(id=20)
    assert server.uuid_short == "77e5a9ae"
    assert server.allocation_id == 10
    # The circular allocations.server_id was applied in the second pass.
    assert Allocation.objects.get(id=10).server_id == 20

    assert Subuser.objects.get(id=1).permissions == [
        "control.start", "websocket.connect",
    ]

    # Sequences were reset: new rows do not collide with imported ids.
    new_user = User.objects.create_user(
        username="newcomer", email="new@example.com", password="pw12345678"
    )
    assert new_user.id > 7


def test_import_aborts_on_case_collision(legacy):
    _seed(legacy, "users", [
        {"id": 1, "uuid": "u1", "username": "Bob", "email": "bob@example.com",
         "password": "x", "language": "en", "root_admin": 0, "use_totp": 0, "gravatar": 1},
        {"id": 2, "uuid": "u2", "username": "bob", "email": "BOB@example.com",
         "password": "x", "language": "en", "root_admin": 0, "use_totp": 0, "gravatar": 1},
    ])
    with pytest.raises(CommandError, match="Case-folding collisions"):
        call_command("import_legacy")
    assert User.objects.count() == 0


def test_import_refuses_non_empty_target(legacy, user):
    with pytest.raises(CommandError, match="not empty"):
        call_command("import_legacy")
