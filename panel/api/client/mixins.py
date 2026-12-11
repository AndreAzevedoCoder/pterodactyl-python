"""
Shared behavior for Client API views: throttling, the application-key guard,
and server scoping with per-action permission declarations.
"""

from django.db.models import Q
from django.utils.functional import cached_property
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated

from panel.api.permissions import ClientApiKeyAllowed, HasServerPermission
from panel.api.throttling import ClientRateThrottle
from panel.core.models import Server


def resolve_server(request, server_id: str) -> Server:
    """Resolve a uuid or short uuid to an accessible server, or 404.

    Inaccessible and unknown servers both raise NotFound so their existence is
    not revealed.
    """
    server = (
        Server.objects.select_related("node", "egg", "allocation", "owner")
        .filter(Q(uuid=server_id) | Q(uuid_short=server_id))
        .first()
    )
    if server is None:
        raise NotFound()

    user = request.user
    if (
        not user.root_admin
        and server.owner_id != user.id
        and not server.subusers.filter(user=user).exists()
    ):
        raise NotFound()
    return server


class ClientApiMixin:
    throttle_classes = [ClientRateThrottle]
    permission_classes = [IsAuthenticated, ClientApiKeyAllowed]


class ServerScopedMixin(ClientApiMixin):
    """Resolves the ``server_id`` URL kwarg (uuid or short uuid) and gates
    actions on subuser permissions.

    ``server_permissions`` maps viewset actions (or lowercase HTTP methods on
    plain views) to permission keys.
    """

    permission_classes = [IsAuthenticated, ClientApiKeyAllowed, HasServerPermission]
    server_permissions: dict = {}
    server_url_kwarg = "server_id"

    @cached_property
    def server(self) -> Server:
        return resolve_server(self.request, self.kwargs[self.server_url_kwarg])

    def get_required_server_permission(self):
        key = getattr(self, "action", None) or self.request.method.lower()
        return self.server_permissions.get(key)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["server"] = self.server
        return context
