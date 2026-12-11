"""
/api/client/servers/{server}/activity.
"""

from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from panel.api.client.account import activity_facets
from panel.api.client.mixins import ServerScopedMixin
from panel.api.pagination import ActivityPagination
from panel.api.serializers.account import ActivityLogSerializer
from panel.core.models import ActivityLog


class ServerActivityViewSet(ServerScopedMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = ActivityLogSerializer
    pagination_class = ActivityPagination

    server_permissions = {"list": "activity.read", "filters": "activity.read"}

    def get_queryset(self):
        queryset = (
            ActivityLog.objects.filter(
                subjects__subject_type="server", subjects__subject_id=self.server.id
            )
            .distinct()
            .order_by("-timestamp")
        )
        event = self.request.query_params.get("event")
        if event:
            queryset = queryset.filter(event__icontains=event)
        return queryset

    @action(detail=False, methods=["get"])
    def filters(self, request, server_id=None):
        return Response(activity_facets(self.get_queryset()))
