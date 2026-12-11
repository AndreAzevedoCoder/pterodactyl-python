import pytest
from rest_framework.test import APIClient

from panel.core.models import (
    Allocation,
    Egg,
    Location,
    Node,
    Server,
    User,
)


@pytest.fixture(autouse=True)
def _clear_cache():
    """Throttle counters and lockouts live in the cache; isolate tests."""
    from django.core.cache import cache

    cache.clear()
    yield


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def user(db):
    return User.objects.create_user(
        username="alice", email="alice@example.com", password="password123"
    )


@pytest.fixture
def admin(db):
    return User.objects.create_superuser(
        username="root", email="root@example.com", password="password123"
    )


@pytest.fixture
def node(db):
    from panel.core.laravel import encrypter

    location = Location.objects.create(short="test")
    return Node.objects.create(
        name="Node 01",
        location=location,
        fqdn="node01.example.test",
        scheme="https",
        memory=8192,
        disk=102400,
        daemon_token_id="abcdefgh12345678",
        daemon_token=encrypter().encrypt("x" * 64),
    )


@pytest.fixture
def egg(db):
    return Egg.objects.create(
        author="test@example.com",
        name="Paper",
        startup="java -Xms128M -Xmx{{SERVER_MEMORY}}M -jar {{SERVER_JARFILE}}",
        docker_images={"Java 21": "ghcr.io/pterodactyl/yolks:java_21"},
    )


@pytest.fixture
def server(db, user, node, egg):
    allocation = Allocation.objects.create(node=node, ip="192.0.2.10", port=25565)
    server = Server.objects.create(
        uuid_short="d3aac109",
        node=node,
        name="Survival",
        owner=user,
        memory=1024,
        swap=0,
        disk=10240,
        io=500,
        cpu=100,
        allocation=allocation,
        egg=egg,
        startup=egg.startup,
        image="ghcr.io/pterodactyl/yolks:java_21",
        status=None,
        installed_at="2026-01-01T00:00:00Z",
    )
    allocation.server = server
    allocation.save()
    return server
