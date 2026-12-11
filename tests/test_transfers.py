"""Server transfer initiation."""

from unittest import mock

import jwt as pyjwt
import pytest

from panel.api.exceptions import DisplayException
from panel.core.laravel import encrypter
from panel.core.models import Allocation, Location, Node, ServerTransfer
from panel.services import transfers
from panel.services.wings import DaemonConnectionError

pytestmark = pytest.mark.django_db


@pytest.fixture
def target_node(db):
    return Node.objects.create(
        name="target", location=Location.objects.create(short="tgt"),
        fqdn="target.example.test", memory=8192, disk=102400,
        daemon_token_id="target1234567890",
        daemon_token=encrypter().encrypt("t" * 64),
    )


@pytest.fixture
def target_allocation(target_node):
    return Allocation.objects.create(node=target_node, ip="192.0.2.80", port=25565)


def test_initiate_transfer(server, target_node, target_allocation):
    with mock.patch("panel.services.transfers.DaemonConnection") as daemon:
        transfer = transfers.initiate(server, target_node, target_allocation.id)

    assert transfer.old_node == server.node_id
    assert transfer.new_node == target_node.id
    assert transfer.successful is None
    target_allocation.refresh_from_db()
    assert target_allocation.server_id == server.id  # destination reserved

    daemon.for_node.assert_called_once_with(server.node)  # source node is told
    method, path = daemon.for_node.return_value.request.call_args.args
    payload = daemon.for_node.return_value.request.call_args.kwargs["json"]
    assert (method, path) == ("POST", f"/api/servers/{server.uuid}/transfer")
    assert payload["url"] == "https://target.example.test:8080/api/transfers"
    assert payload["token"].startswith("Bearer ")

    # The JWT is signed with the TARGET node's token and scoped to transfers.
    decoded = pyjwt.decode(
        payload["token"].removeprefix("Bearer "),
        "t" * 64,
        algorithms=["HS256"],
        audience="https://target.example.test:8080",
        options={"verify_iss": False},
    )
    assert decoded["scope"] == "transfer"
    assert decoded["sub"] == server.uuid


def test_initiate_rolls_back_on_daemon_failure(server, target_node, target_allocation):
    with mock.patch("panel.services.transfers.DaemonConnection") as daemon:
        daemon.for_node.return_value.request.side_effect = DaemonConnectionError("down")
        with pytest.raises(DaemonConnectionError):
            transfers.initiate(server, target_node, target_allocation.id)

    assert ServerTransfer.objects.count() == 0
    target_allocation.refresh_from_db()
    assert target_allocation.server_id is None


def test_initiate_rejects_same_node(server, node):
    spare = Allocation.objects.create(node=node, ip="192.0.2.81", port=25570)
    with pytest.raises(DisplayException):
        transfers.initiate(server, node, spare.id)


def test_initiate_rejects_taken_allocation(server, target_node, target_allocation, db):
    from panel.core.models import User

    other_owner = User.objects.create_user(
        username="zoe", email="zoe@example.com", password="pw12345678"
    )
    target_allocation.server = server  # already assigned
    target_allocation.save()
    with pytest.raises(DisplayException):
        transfers.initiate(server, target_node, target_allocation.id)
