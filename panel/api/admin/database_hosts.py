"""
/api/admin/database-hosts — host CRUD with a mandatory synchronous connection
test on every create/update (there is no separate test endpoint, matching the
PHP panel).
"""

from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.response import Response

from panel.api.admin.mixins import AdminApiMixin
from panel.api.exceptions import DisplayException
from panel.core import activity
from panel.core.laravel import encrypter
from panel.core.models import DatabaseHost, Node


class DatabaseHostSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, allow_null=True)
    node_id = serializers.PrimaryKeyRelatedField(
        source="node", queryset=Node.objects.all(), required=False, allow_null=True
    )
    databases_count = serializers.IntegerField(source="databases.count", read_only=True)
    host = serializers.RegexField(r"^[\w\-\.]+$")

    class Meta:
        model = DatabaseHost
        fields = [
            "id", "name", "host", "port", "username", "password", "node_id",
            "max_databases", "databases_count", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "max_databases", "created_at", "updated_at"]

    def validate_port(self, value):
        if not 1 <= value <= 65535:
            raise serializers.ValidationError("The port must be between 1 and 65535.")
        return value

    def save(self, **kwargs):
        password = self.validated_data.pop("password", None)
        if self.instance is None:
            # Create always encrypts, even an empty password.
            kwargs["password"] = encrypter().encrypt(password or "")
        elif password:
            # On update a blank/absent password keeps the stored one.
            kwargs["password"] = encrypter().encrypt(password)
        return super().save(**kwargs)


class AdminDatabaseHostViewSet(AdminApiMixin, viewsets.ModelViewSet):
    serializer_class = DatabaseHostSerializer
    queryset = DatabaseHost.objects.select_related("node").order_by("id")
    filter_backends = [SearchFilter]
    search_fields = ["name", "host"]
    http_method_names = ["get", "post", "put", "patch", "delete"]

    def perform_create(self, serializer):
        host = serializer.save()
        self._test_connection(host)
        activity.log_request(
            self.request, "admin:database-host.create", properties={"name": host.name}
        )

    def perform_update(self, serializer):
        host = serializer.save()
        self._test_connection(host)
        activity.log_request(
            self.request, "admin:database-host.update", properties={"name": host.name}
        )

    def perform_destroy(self, host):
        if host.databases.exists():
            raise DisplayException(
                "Cannot delete a database host that has databases provisioned on it."
            )
        host.delete()

    def _test_connection(self, host):
        from panel.services import database_management

        try:
            connection = database_management._connect(host)
            connection.close()
        except Exception as exc:
            raise DisplayException(
                "There was an error while trying to connect to the host or while "
                f'executing a query: "{exc}"'
            )

    @action(detail=True, methods=["get"])
    def databases(self, request, pk=None):
        host = self.get_object()
        rows = host.databases.select_related("server").order_by("id")
        return Response(
            [
                {
                    "id": database.id,
                    "server": {"id": database.server_id, "name": database.server.name},
                    "name": database.database,
                    "username": database.username,
                    "connections_from": database.remote,
                    "max_connections": database.max_connections,
                }
                for database in rows
            ]
        )
