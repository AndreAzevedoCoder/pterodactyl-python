"""
DRF permission classes for the Client API.
"""

from rest_framework.permissions import BasePermission

from panel.core.models import ApiKey
from panel.core.permissions import user_has_permission


class ClientApiKeyAllowed(BasePermission):
    """Application (`ptla_`) keys may not call client endpoints."""

    message = (
        "You are attempting to use an application API key on an endpoint that "
        "requires a client API key."
    )

    def has_permission(self, request, view):
        auth = request.auth
        return not (
            isinstance(auth, ApiKey) and auth.key_type == ApiKey.TYPE_APPLICATION
        )


class HasServerPermission(BasePermission):
    """Checks the subuser permission a server-scoped view declares.

    The view maps its actions (or HTTP methods for plain APIViews) to
    permission keys via ``server_permissions``; a missing/None entry means the
    action only requires server access, which ``view.server`` already enforced
    by raising 404 for inaccessible servers.
    """

    message = "You do not have permission to perform this action on this server."

    def has_permission(self, request, view):
        permission = view.get_required_server_permission()
        if permission is None:
            return True
        return user_has_permission(request.user, view.server, permission)
