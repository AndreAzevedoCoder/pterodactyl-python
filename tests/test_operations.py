"""Schedule runner, password reset flow, avatars, and resource caching."""

import io
from unittest import mock

import pytest
from django.core import mail
from django.core.management import call_command
from django.utils import timezone

from panel.core.models import Backup, Schedule, Task

pytestmark = pytest.mark.django_db


@pytest.fixture
def due_schedule(server):
    return Schedule.objects.create(
        server=server,
        name="Nightly",
        cron_minute="0", cron_hour="4", cron_day_of_month="*",
        cron_month="*", cron_day_of_week="*",
        is_active=True, is_processing=False,
        next_run_at=timezone.now(),
    )


def test_runner_executes_tasks_in_order(due_schedule, server):
    Task.objects.create(
        schedule=due_schedule, sequence_id=2, action="command", payload="save-all",
        time_offset=0,
    )
    Task.objects.create(
        schedule=due_schedule, sequence_id=1, action="power", payload="restart",
        time_offset=0,
    )

    with mock.patch(
        "panel.core.management.commands.process_schedules.ServerClient"
    ) as client:
        call_command("process_schedules", "--no-wait")

    calls = client.return_value.method_calls
    assert calls[0] == mock.call.power("restart")
    assert calls[1] == mock.call.send_commands(["save-all"])

    due_schedule.refresh_from_db()
    assert due_schedule.is_processing is False
    assert due_schedule.last_run_at is not None
    assert due_schedule.next_run_at > timezone.now()


def test_runner_skips_offline_when_only_when_online(due_schedule, server):
    due_schedule.only_when_online = True
    due_schedule.save()
    Task.objects.create(
        schedule=due_schedule, sequence_id=1, action="power", payload="restart",
        time_offset=0,
    )

    with mock.patch(
        "panel.core.management.commands.process_schedules.ServerClient"
    ) as client:
        client.return_value.details.return_value = {"state": "offline"}
        call_command("process_schedules", "--no-wait")

    client.return_value.power.assert_not_called()
    due_schedule.refresh_from_db()
    assert due_schedule.next_run_at > timezone.now()  # still rescheduled


def test_runner_backup_task_prunes_oldest(due_schedule, server):
    server.backup_limit = 1
    server.save()
    old = Backup.objects.create(server=server, name="Old", disk="wings")
    Task.objects.create(
        schedule=due_schedule, sequence_id=1, action="backup", payload="",
        time_offset=0,
    )

    with mock.patch(
        "panel.core.management.commands.process_schedules.BackupsClient"
    ):
        call_command("process_schedules", "--no-wait")

    old.refresh_from_db()
    assert old.deleted_at is not None
    assert server.backups.filter(deleted_at__isnull=True).count() == 1


def test_password_reset_flow(api, user):
    response = api.post("/auth/password", {"email": "alice@example.com"}, format="json")
    assert response.status_code == 200
    assert len(mail.outbox) == 1
    body = mail.outbox[0].body
    token = body.split("/auth/password/reset/")[1].split("?")[0]

    # Probing an unknown email answers identically and sends nothing.
    api.post("/auth/password", {"email": "ghost@example.com"}, format="json")
    assert len(mail.outbox) == 1

    reset = api.post(
        "/auth/password/reset",
        {
            "email": "alice@example.com",
            "token": token,
            "password": "brand-new-pass1",
            "password_confirmation": "brand-new-pass1",
        },
        format="json",
    )
    assert reset.status_code == 204
    user.refresh_from_db()
    assert user.check_password("brand-new-pass1")

    # The token is single-use: it embeds the password hash.
    replay = api.post(
        "/auth/password/reset",
        {
            "email": "alice@example.com",
            "token": token,
            "password": "another-pass-2",
            "password_confirmation": "another-pass-2",
        },
        format="json",
    )
    assert replay.status_code == 400


def test_install_notification_mail(api, node, server):
    server.installed_at = None
    server.save()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {node.daemon_token_id}.{'x' * 64}")
    api.post(
        f"/api/remote/servers/{server.uuid}/install", {"successful": True}, format="json"
    )
    assert len(mail.outbox) == 1
    assert "Survival" in mail.outbox[0].body

    # Subsequent (re)installs don't mail again.
    api.post(
        f"/api/remote/servers/{server.uuid}/install", {"successful": True}, format="json"
    )
    assert len(mail.outbox) == 1


def test_avatar_upload_and_delete(api, user, tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)
    api.force_authenticate(user)

    png = io.BytesIO(b"\x89PNG\r\n\x1a\n fake")
    png.name = "me.png"
    response = api.post("/api/client/account/avatar", {"avatar": png}, format="multipart")
    assert response.status_code == 200
    user.refresh_from_db()
    assert user.avatar.startswith("/media/avatars/")

    assert api.delete("/api/client/account/avatar").status_code == 204
    user.refresh_from_db()
    assert user.avatar is None


def test_resources_endpoint_caches(api, user, server):
    from django.core.cache import cache

    cache.clear()
    api.force_authenticate(user)
    payload = {"state": "running", "utilization": {}}
    with mock.patch("panel.api.client.servers.ServerClient") as client:
        client.return_value.details.return_value = payload
        api.get(f"/api/client/servers/{server.uuid_short}/resources")
        api.get(f"/api/client/servers/{server.uuid_short}/resources")
    assert client.return_value.details.call_count == 1  # second hit was cached
