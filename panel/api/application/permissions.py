"""
Access control for /api/application.

Every route requires a root administrator. The authenticating credential may
be an admin session, an account (`ptlc_`) key — which bypasses the ACL since
root_admin already proves authority — or an application (`ptla_`) key, which
is additionally gated by its per-resource ACL bitmask (the legacy ``r_*``
columns: READ=1, WRITE=2).
"""

from rest_framework.permissions import SAFE_METHODS, BasePermission

from panel.core.models import ApiKey

ACL_NONE = 0
ACL_READ = 1
ACL_WRITE = 2

RESOURCES = [
    "servers", "nodes", "allocations", "users",
    "locations", "eggs", "database_hosts", "server_databases",
]


def acl_can(key: ApiKey, resource: str, action: int) -> bool:
    permission = getattr(key, f"r_{resource}", 0) or 0
    return action != ACL_NONE and (permission & action) == action


def can_manage_administrators(request) -> bool:
    """An application key may only manage root-admin users when it holds
    WRITE on every resource. Sessions and account keys always may."""
    key = request.auth
    if not isinstance(key, ApiKey) or key.key_type != ApiKey.TYPE_APPLICATION:
        return True
    return all(acl_can(key, resource, ACL_WRITE) for resource in RESOURCES)


class IsApplicationRequest(BasePermission):
    message = "This account does not have permission to access the API."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated and user.root_admin):
            return False

        key = request.auth
        if not isinstance(key, ApiKey) or key.key_type != ApiKey.TYPE_APPLICATION:
            return True  # session or account key: root_admin is enough

        resource = getattr(view, "acl_resource", None)
        if resource is None:
            return False  # programmer error: every application view declares one
        action = ACL_READ if request.method in SAFE_METHODS else ACL_WRITE
        overrides = getattr(view, "acl_overrides", {})
        view_action = getattr(view, "action", None)
        if view_action in overrides:
            action = overrides[view_action]
        return acl_can(key, resource, action)
