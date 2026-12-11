"""
/api/admin odds and ends: disabling a user's 2FA, and the admin activity feed
(events prefixed ``admin:``).
"""

from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from panel.api.admin.mixins import AdminApiMixin
from panel.api.client.account import activity_facets
from panel.api.pagination import ActivityPagination
from panel.api.serializers.account import ActivityLogSerializer
from panel.core import activity
from panel.core.models import ActivityLog, User
from panel.services import two_factor


class DisableUserTwoFactorView(AdminApiMixin, APIView):
    def post(self, request, user_id):
        user = User.objects.filter(id=user_id).first()
        if user is None:
            raise NotFound()

        had_totp = user.use_totp
        two_factor.disable(user)
        if had_totp:
            activity.log_request(request, "user:two-factor.delete", subjects=[user])
        activity.log_request(
            request, "admin:user.disable-2fa", properties={"email": user.email}
        )
        return Response(status=204)


class AdminActivityViewSet(AdminApiMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = ActivityLogSerializer
    pagination_class = ActivityPagination

    def get_queryset(self):
        queryset = ActivityLog.objects.filter(event__startswith="admin:").order_by(
            "-timestamp", "-id"
        )
        event = self.request.query_params.get("event")
        if event:
            queryset = queryset.filter(event__icontains=event)
        return queryset

    @action(detail=False, methods=["get"])
    def filters(self, request):
        return Response(activity_facets(self.get_queryset()))
