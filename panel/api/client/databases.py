"""
/api/client/servers/{server}/databases — panel records plus the actual
MySQL/MariaDB user management on the configured database host.
"""


from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from panel.api.client.mixins import ServerScopedMixin
from panel.api.exceptions import DisplayException
from panel.api.serializers.servers import DatabaseSerializer
from panel.core import activity
from panel.core.laravel import encrypter
from panel.core.models import Database, DatabaseHost
from panel.core.permissions import user_has_permission
from panel.services import database_management


class DatabaseCreateSerializer(serializers.Serializer):
    database = serializers.RegexField(
        regex=r"^[A-Za-z0-9_\-.]{1,48}$",
        error_messages={
            "invalid": "Database names may only contain alphanumerics, dashes, underscores, and periods."
        },
    )
    remote = serializers.RegexField(
        regex=r"^[0-9%.]{1,15}$",
        default="%",
        error_messages={"invalid": "The remote must be a valid connection address."},
    )


class DatabaseViewSet(
    ServerScopedMixin,
    mixins.ListModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = DatabaseSerializer
    pagination_class = None

    server_permissions = {
        "list": "database.read",
        "create": "database.create",
        "destroy": "database.delete",
        "rotate_password": "database.update",
    }

    def get_queryset(self):
        return self.server.databases.select_related("database_host").order_by("id")

    def create(self, request, server_id=None):
        server = self.server
        serializer = DatabaseCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        limit = server.database_limit or 0
        if limit <= 0 or server.databases.count() >= limit:
            raise DisplayException("The database limit for this server has been reached.")

        host = (
            DatabaseHost.objects.filter(node=server.node).first()
            or DatabaseHost.objects.first()
        )
        if host is None:
            raise DisplayException("No database host is configured for this server's node.")

        remote = serializer.validated_data["remote"]
        database_name = f"s{server.id}_{serializer.validated_data['database']}"
        username = f"u{server.id}_{database_management.generate_password(10)}"
        password = database_management.generate_password()

        if Database.objects.filter(
            database_host=host, server=server, database=database_name
        ).exists():
            raise DisplayException("A database with that name already exists for this server.")

        database_management.create_database(host, database_name, username, remote, password)
        database = Database.objects.create(
            server=server,
            database_host=host,
            database=database_name,
            username=username,
            remote=remote,
            password=encrypter().encrypt(password),
        )
        activity.log_request(
            request, "server:database.create",
            subjects=[server], properties={"name": database_name},
        )
        data = DatabaseSerializer(
            database, context={**self.get_serializer_context(), "show_password": True}
        ).data
        return Response(data)

    @action(detail=True, methods=["post"], url_path="rotate-password")
    def rotate_password(self, request, server_id=None, pk=None):
        database = self.get_object()
        password = database_management.generate_password()
        database_management.rotate_password(
            database.database_host, database.username, database.remote, password
        )
        database.password = encrypter().encrypt(password)
        database.save(update_fields=["password", "updated_at"])
        activity.log_request(
            request, "server:database.rotate-password",
            subjects=[self.server], properties={"name": database.database},
        )

        show = user_has_permission(request.user, self.server, "database.view_password")
        data = DatabaseSerializer(
            database, context={**self.get_serializer_context(), "show_password": show}
        ).data
        return Response(data)

    def perform_destroy(self, database):
        database_management.delete_database(
            database.database_host, database.database, database.username, database.remote
        )
        name = database.database
        database.delete()
        activity.log_request(
            self.request, "server:database.delete",
            subjects=[self.server], properties={"name": name},
        )
