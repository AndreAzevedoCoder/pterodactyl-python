"""
/api/client/servers/{server}/users — subuser management, looked up by the
subuser's user uuid.
"""

from rest_framework import viewsets
from rest_framework.exceptions import NotFound

from panel.api.client.mixins import ServerScopedMixin
from panel.api.exceptions import DisplayException
from panel.api.serializers.servers import SubuserSerializer


class SubuserViewSet(ServerScopedMixin, viewsets.ModelViewSet):
    serializer_class = SubuserSerializer
    pagination_class = None
    http_method_names = ["get", "post", "put", "patch", "delete"]

    server_permissions = {
        "list": "user.read",
        "retrieve": "user.read",
        "create": "user.create",
        "update": "user.update",
        "partial_update": "user.update",
        "destroy": "user.delete",
    }

    def get_queryset(self):
        return self.server.subusers.select_related("user").order_by("id")

    def get_object(self):
        subuser = self.get_queryset().filter(user__uuid=self.kwargs["pk"]).first()
        if subuser is None:
            raise NotFound()
        return subuser

    def perform_create(self, serializer):
        from panel.core import activity

        subuser = serializer.save()
        activity.log_request(
            self.request, "server:subuser.create",
            subjects=[self.server], properties={"email": subuser.user.email},
        )

    def perform_update(self, serializer):
        from panel.core import activity

        if serializer.instance.user_id == self.request.user.id:
            raise DisplayException("You cannot modify your own subuser account.")
        subuser = serializer.save()
        activity.log_request(
            self.request, "server:subuser.update",
            subjects=[self.server], properties={"email": subuser.user.email},
        )

    def perform_destroy(self, subuser):
        from panel.core import activity

        if subuser.user_id == self.request.user.id:
            raise DisplayException("You cannot delete your own subuser account.")
        email = subuser.user.email
        subuser.delete()
        activity.log_request(
            self.request, "server:subuser.delete",
            subjects=[self.server], properties={"email": email},
        )
