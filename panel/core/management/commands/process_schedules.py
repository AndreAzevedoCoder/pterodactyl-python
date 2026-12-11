"""
Process due server schedules — the port of the PHP panel's
``schedule:process`` / ProcessRunnableCommand. Run it every minute from cron:

    * * * * * cd /srv/panel/python && ./manage.py process_schedules

Tasks run in sequence order; ``time_offset`` waits between tasks (capped so a
misconfigured schedule cannot wedge the runner); ``continue_on_failure``
decides whether a failing task aborts the rest. Schedules flagged
``only_when_online`` are skipped unless the daemon reports the server running.
"""

import time

from croniter import croniter
from django.core.management.base import BaseCommand
from django.utils import timezone

from panel.core.models import Backup, Schedule, Server, Task
from panel.services.wings import BackupsClient, DaemonConnectionError, ServerClient

MAX_OFFSET_WAIT = 60  # seconds a synchronous runner is willing to sleep per task


class Command(BaseCommand):
    help = "Run all schedules whose next_run_at has passed."

    def add_arguments(self, parser):
        parser.add_argument(
            "--no-wait", action="store_true",
            help="Ignore task time offsets (useful for tests).",
        )

    def handle(self, *args, **options):
        due = Schedule.objects.filter(
            is_active=True, next_run_at__lte=timezone.now()
        ).select_related("server__node")

        for schedule in due:
            self.stdout.write(f"Processing schedule [{schedule.id}] {schedule.name}")
            self.process(schedule, wait=not options["no_wait"])

    def process(self, schedule: Schedule, *, wait: bool = True):
        server = schedule.server
        Schedule.objects.filter(id=schedule.id).update(is_processing=True)
        try:
            if schedule.only_when_online and not self._is_online(server):
                self.stdout.write("  server offline, skipped")
                return

            for task in schedule.tasks.order_by("sequence_id"):
                if wait and task.time_offset:
                    time.sleep(min(task.time_offset, MAX_OFFSET_WAIT))
                try:
                    self._run_task(server, task)
                except DaemonConnectionError as exc:
                    self.stderr.write(f"  task {task.id} failed: {exc}")
                    if not task.continue_on_failure:
                        break
        finally:
            now = timezone.now()
            schedule.refresh_from_db()
            schedule.is_processing = False
            schedule.last_run_at = now
            schedule.next_run_at = croniter(schedule.cron_expression, now).get_next(
                ret_type=type(now)
            )
            schedule.save(
                update_fields=["is_processing", "last_run_at", "next_run_at", "updated_at"]
            )

    def _is_online(self, server: Server) -> bool:
        try:
            details = ServerClient(server).details()
        except DaemonConnectionError:
            return False
        return details.get("state") == "running"

    def _run_task(self, server: Server, task: Task):
        if task.action == Task.ACTION_POWER:
            ServerClient(server).power(task.payload.strip().lower())
        elif task.action == Task.ACTION_COMMAND:
            ServerClient(server).send_commands([task.payload])
        elif task.action == Task.ACTION_BACKUP:
            active = server.backups.filter(deleted_at__isnull=True).count()
            if server.backup_limit and active >= server.backup_limit:
                # Match the panel: prune the oldest unlocked backup to make room.
                oldest = (
                    server.backups.filter(deleted_at__isnull=True, is_locked=False)
                    .order_by("created_at")
                    .first()
                )
                if oldest is None:
                    raise DaemonConnectionError(
                        "Backup limit reached and every backup is locked.", 400
                    )
                BackupsClient(server).delete(oldest)
                oldest.soft_delete()
            backup = Backup.objects.create(
                server=server,
                name=timezone.now().strftime("Scheduled backup at %Y-%m-%d %H:%M:%S"),
                ignored_files=[
                    line for line in (task.payload or "").splitlines() if line
                ],
                disk="wings",
            )
            BackupsClient(server).create(backup, backup.disk)
