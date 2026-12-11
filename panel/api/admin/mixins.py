"""
Access control for /api/admin: root administrators using a session or an
account (`ptlc_`) key. Application keys are explicitly rejected — the reverse
of /api/application. A few high-sensitivity endpoints additionally require a
session (no API key of any kind).
"""

from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.throttling import UserRateThrottle

from panel.core.models import ApiKey


class IsAdminRequest(BasePermission):
    message = "This action is unauthorized."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated and user.root_admin):
            return False
        if isinstance(request.auth, ApiKey) and request.auth.key_type == ApiKey.TYPE_APPLICATION:
            self.message = (
                "You are attempting to use an application API key on an endpoint "
                "that does not accept them."
            )
            return False
        return True


class RequiresSession(BasePermission):
    """The endpoint leaks node secrets; only a browser session may call it."""

    message = "This endpoint requires session authentication."

    def has_permission(self, request, view):
        return not isinstance(request.auth, ApiKey)


class AdminRateThrottle(UserRateThrottle):
    scope = "admin"


class AdminApiMixin:
    throttle_classes = [AdminRateThrottle]
    permission_classes = [IsAuthenticated, IsAdminRequest]
