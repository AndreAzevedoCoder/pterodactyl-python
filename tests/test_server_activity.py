"""Server activity log endpoints."""

from unittest import mock

import pytest

pytestmark = pytest.mark.django_db


def test_server_activity_records_and_lists(api, user, server):
    api.force_authenticate(user)
    with mock.patch("panel.api.client.servers.ServerClient"):
        api.post(
            f"/api/client/servers/{server.uuid_short}/power",
            {"signal": "start"},
            format="json",
        )

    body = api.get(f"/api/client/servers/{server.uuid_short}/activity").json()
    assert body["count"] == 1
    assert body["results"][0]["event"] == "server:power.start"
    assert body["results"][0]["actor"]["username"] == "alice"

    filters = api.get(
        f"/api/client/servers/{server.uuid_short}/activity/filters"
    ).json()
    assert filters["events"] == ["server:power.start"]


def test_server_activity_requires_permission(api, server, db):
    from panel.core.models import Subuser, User

    viewer = User.objects.create_user(
        username="frank", email="frank@example.com", password="pw12345678"
    )
    Subuser.objects.create(server=server, user=viewer, permissions=["control.start"])
    api.force_authenticate(viewer)
    response = api.get(f"/api/client/servers/{server.uuid_short}/activity")
    assert response.status_code == 403
