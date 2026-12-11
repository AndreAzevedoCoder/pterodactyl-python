"""
/api/application/users — administrative user management.
"""

from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from rest_framework.exceptions import PermissionDenied

from panel.api.application.mixins import ApplicationApiMixin
from panel.api.application.permissions import can_manage_administrators
from panel.api.application.serializers import AdminUserSerializer
from panel.api.exceptions import DisplayException
from panel.core.models import User


class AdminUserViewSet(ApplicationApiMixin, viewsets.ModelViewSet):
    acl_resource = "users"
    serializer_class = AdminUserSerializer
    queryset = User.objects.order_by("id")
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["username", "email", "external_id", "uuid"]
    ordering_fields = ["id", "username", "email", "created_at"]
    http_method_names = ["get", "post", "patch", "put", "delete"]

    def _guard_admin_management(self, target_is_admin: bool):
        """A scoped application key may only touch root-admin accounts when it
        holds WRITE on every resource."""
        if target_is_admin and not can_manage_administrators(self.request):
            raise PermissionDenied(
                "This API key does not have permission to manage administrator accounts."
            )

    def perform_create(self, serializer):
        self._guard_admin_management(
            bool(serializer.validated_data.get("root_admin", False))
        )
        serializer.save()

    def perform_update(self, serializer):
        self._guard_admin_management(
            serializer.instance.root_admin
            or bool(serializer.validated_data.get("root_admin", False))
        )
        serializer.save()

    def perform_destroy(self, user):
        self._guard_admin_management(user.root_admin)
        if user.servers.exists():
            raise DisplayException(
                "Cannot delete a user with active servers attached to their account."
            )
        if user.id == self.request.user.id:
            raise DisplayException("You cannot delete your own account.")
        user.delete()

    @action(detail=False, methods=["get"], url_path=r"external/(?P<external_id>[^/]+)")
    def external(self, request, external_id=None):
        user = get_object_or_404(User, external_id=external_id)
        return Response(self.get_serializer(user).data)
