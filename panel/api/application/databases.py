"""
/api/application/servers/{id}/databases — administrative database management
with an explicitly chosen database host.
"""

from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from panel.api.application.mixins import ApplicationApiMixin
from panel.api.application.serializers import AdminDatabaseSerializer
from panel.api.exceptions import DisplayException
from panel.core.laravel import encrypter
from panel.core.models import Database, DatabaseHost, Server
from panel.services import database_management


class AdminDatabaseCreateSerializer(serializers.Serializer):
    database = serializers.RegexField(r"^[\w\-]{1,48}$")
    remote = serializers.RegexField(r"^[0-9%.]{1,15}$", default="%")
    host = serializers.PrimaryKeyRelatedField(queryset=DatabaseHost.objects.all())


class AdminServerDatabaseViewSet(
    ApplicationApiMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    acl_resource = "server_databases"
    serializer_class = AdminDatabaseSerializer
    pagination_class = None

    @property
    def server(self) -> Server:
        server = Server.objects.filter(id=self.kwargs["server_id"]).first()
        if server is None:
            raise NotFound()
        return server

    def get_queryset(self):
        return self.server.databases.select_related("database_host").order_by("id")

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.request.query_params.get("include") == "password":
            context["show_password"] = True
        return context

    def create(self, request, server_id=None):
        server = self.server
        serializer = AdminDatabaseCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if (
            server.database_limit is not None
            and server.databases.count() >= server.database_limit
        ):
            raise DisplayException(
                "Operation aborted: creating a new database would put this server over the defined limit."
            )

        host = data["host"]
        prefix = f"s{server.id}_"
        database_name = prefix + data["database"][: 48 - len(prefix)]
        if Database.objects.filter(
            database_host=host, server=server, database=database_name
        ).exists():
            raise DisplayException("A database with that name already exists for this server.")

        username = f"u{server.id}_{database_management.generate_password(10)}"
        password = database_management.generate_password()
        database_management.create_database(
            host, database_name, username, data["remote"], password
        )
        database = Database.objects.create(
            server=server,
            database_host=host,
            database=database_name,
            username=username,
            remote=data["remote"],
            password=encrypter().encrypt(password),
        )
        return Response(
            AdminDatabaseSerializer(
                database, context={**self.get_serializer_context(), "show_password": True}
            ).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"], url_path="reset-password")
    def reset_password(self, request, server_id=None, pk=None):
        database = self.get_object()
        password = database_management.generate_password()
        database_management.rotate_password(
            database.database_host, database.username, database.remote, password
        )
        database.password = encrypter().encrypt(password)
        database.save(update_fields=["password", "updated_at"])
        return Response(status=204)

    def perform_destroy(self, database):
        # Remote drops run first: a host failure aborts and keeps the record.
        database_management.delete_database(
            database.database_host, database.database, database.username, database.remote
        )
        database.delete()
