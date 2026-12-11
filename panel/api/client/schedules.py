"""
/api/client/servers/{server}/schedules and their nested tasks.
"""

from croniter import croniter
from django.db.models import F
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from panel.api.client.mixins import ServerScopedMixin
from panel.api.exceptions import DisplayException
from panel.api.serializers.servers import ScheduleSerializer, TaskSerializer
from panel.core import activity
from panel.core.models import Schedule

MAX_TASKS_PER_SCHEDULE = 10


def next_run_at(schedule: Schedule):
    return croniter(schedule.cron_expression, timezone.now()).get_next(
        ret_type=type(timezone.now())
    )


class ScheduleViewSet(ServerScopedMixin, viewsets.ModelViewSet):
    serializer_class = ScheduleSerializer
    pagination_class = None
    http_method_names = ["get", "post", "put", "patch", "delete"]

    server_permissions = {
        "list": "schedule.read",
        "retrieve": "schedule.read",
        "create": "schedule.create",
        "update": "schedule.update",
        "partial_update": "schedule.update",
        "destroy": "schedule.delete",
        "execute": "schedule.update",
    }

    def get_queryset(self):
        return self.server.schedules.prefetch_related("tasks").order_by("id")

    def perform_create(self, serializer):
        schedule = serializer.save(server=self.server, is_processing=False)
        schedule.next_run_at = next_run_at(schedule)
        schedule.save(update_fields=["next_run_at", "updated_at"])
        activity.log_request(
            self.request, "server:schedule.create",
            subjects=[self.server], properties={"name": schedule.name},
        )

    def perform_update(self, serializer):
        schedule = serializer.save()
        schedule.next_run_at = next_run_at(schedule)
        schedule.save(update_fields=["next_run_at", "updated_at"])
        activity.log_request(
            self.request, "server:schedule.update",
            subjects=[self.server], properties={"name": schedule.name},
        )

    def perform_destroy(self, schedule):
        name = schedule.name
        schedule.delete()
        activity.log_request(
            self.request, "server:schedule.delete",
            subjects=[self.server], properties={"name": name},
        )

    @action(detail=True, methods=["post"])
    def execute(self, request, server_id=None, pk=None):
        schedule = self.get_object()
        if not schedule.is_active:
            raise DisplayException("Cannot trigger a schedule that is not currently active.")
        if schedule.is_processing:
            raise DisplayException("This schedule is already being processed.")

        schedule.is_processing = True
        schedule.next_run_at = timezone.now()
        schedule.save(update_fields=["is_processing", "next_run_at", "updated_at"])
        activity.log_request(
            request, "server:schedule.execute",
            subjects=[self.server], properties={"name": schedule.name},
        )
        return Response(status=status.HTTP_202_ACCEPTED)


class TaskViewSet(
    ServerScopedMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = TaskSerializer
    http_method_names = ["post", "put", "patch", "delete"]

    server_permissions = {
        "create": "schedule.update",
        "update": "schedule.update",
        "partial_update": "schedule.update",
        "destroy": "schedule.update",
    }

    @property
    def schedule(self) -> Schedule:
        schedule = self.server.schedules.filter(id=self.kwargs["schedule_id"]).first()
        if schedule is None:
            raise NotFound()
        return schedule

    def get_queryset(self):
        return self.schedule.tasks.all()

    def perform_create(self, serializer):
        schedule = self.schedule
        if schedule.tasks.count() >= MAX_TASKS_PER_SCHEDULE:
            raise DisplayException(
                f"Schedules may not have more than {MAX_TASKS_PER_SCHEDULE} tasks."
            )
        last = schedule.tasks.order_by("-sequence_id").first()
        task = serializer.save(
            schedule=schedule, sequence_id=(last.sequence_id + 1) if last else 1
        )
        activity.log_request(
            self.request, "server:task.create",
            subjects=[self.server], properties={"name": schedule.name, "action": task.action},
        )

    def perform_destroy(self, task):
        schedule = task.schedule
        sequence = task.sequence_id
        task.delete()
        schedule.tasks.filter(sequence_id__gt=sequence).update(
            sequence_id=F("sequence_id") - 1
        )
        activity.log_request(
            self.request, "server:task.delete",
            subjects=[self.server], properties={"name": schedule.name},
        )
