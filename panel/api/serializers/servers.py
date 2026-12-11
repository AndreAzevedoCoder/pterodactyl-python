"""
Serializers for server-scoped resources.

Permission-sensitive fields (allocations, startup variables, database
passwords) read the requesting user from the serializer context and degrade
gracefully rather than leaking data.
"""

import secrets
import string

from croniter import croniter
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from panel.api.serializers.account import UserSummarySerializer
from panel.core.laravel import encrypter
from panel.core.models import (
    Allocation,
    Backup,
    Database,
    Egg,
    Schedule,
    Server,
    Subuser,
    Task,
    User,
)
from panel.core.permissions import all_permission_keys, user_has_permission


class AllocationSerializer(serializers.ModelSerializer):
    is_default = serializers.SerializerMethodField()

    class Meta:
        model = Allocation
        fields = ["id", "ip", "ip_alias", "port", "notes", "is_default"]
        read_only_fields = ["id", "ip", "ip_alias", "port", "is_default"]

    def get_is_default(self, allocation) -> bool:
        return self.context["server"].allocation_id == allocation.id


class EggSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Egg
        fields = ["uuid", "name"]


class EggVariableSerializer(serializers.Serializer):
    """Read shape for an egg variable resolved against a server.

    Hidden (non-user-viewable) variables must never be serialized for a
    client; doing so is a programming error, not a data condition.
    """

    name = serializers.CharField(read_only=True)
    description = serializers.CharField(read_only=True)
    env_variable = serializers.CharField(read_only=True)
    default_value = serializers.CharField(read_only=True)
    server_value = serializers.CharField(read_only=True, allow_null=True)
    is_editable = serializers.BooleanField(source="user_editable", read_only=True)
    rules = serializers.CharField(read_only=True, allow_null=True)

    def to_representation(self, variable):
        if not variable.user_viewable:
            raise RuntimeError("Refusing to serialize a hidden egg variable for a client.")
        return super().to_representation(variable)


class ServerSerializer(serializers.ModelSerializer):
    identifier = serializers.CharField(source="uuid_short", read_only=True)
    is_owner = serializers.SerializerMethodField()
    node = serializers.CharField(source="node.name", read_only=True)
    is_node_under_maintenance = serializers.BooleanField(
        source="node.maintenance_mode", read_only=True
    )
    sftp_details = serializers.SerializerMethodField()
    limits = serializers.SerializerMethodField()
    feature_limits = serializers.SerializerMethodField()
    invocation = serializers.SerializerMethodField()
    docker_image = serializers.CharField(source="image", read_only=True)
    egg = EggSummarySerializer(read_only=True)
    egg_features = serializers.JSONField(source="egg.features", read_only=True)
    egg_tags = serializers.SerializerMethodField()
    is_suspended = serializers.SerializerMethodField()
    is_installing = serializers.SerializerMethodField()
    is_transferring = serializers.SerializerMethodField()
    allocations = serializers.SerializerMethodField()
    variables = serializers.SerializerMethodField()

    class Meta:
        model = Server
        fields = [
            "id", "uuid", "identifier", "name", "description", "status",
            "is_owner", "node", "is_node_under_maintenance", "sftp_details",
            "limits", "feature_limits", "invocation", "docker_image",
            "egg", "egg_features", "egg_tags",
            "is_suspended", "is_installing", "is_transferring",
            "allocations", "variables",
        ]

    @property
    def _user(self):
        return self.context["request"].user

    def get_is_owner(self, server) -> bool:
        return server.owner_id == self._user.id

    def get_sftp_details(self, server) -> dict:
        return {"ip": server.node.fqdn, "port": server.node.daemon_sftp}

    def get_limits(self, server) -> dict:
        return {
            "memory": server.memory,
            "swap": server.swap,
            "disk": server.disk,
            "io": server.io,
            "cpu": server.cpu,
            "threads": server.threads,
            "oom_disabled": server.oom_disabled,
        }

    def get_feature_limits(self, server) -> dict:
        return {
            "databases": server.database_limit,
            "allocations": server.allocation_limit,
            "backups": server.backup_limit,
        }

    def get_invocation(self, server) -> str:
        hide = not user_has_permission(self._user, server, "startup.read")
        return server.startup_command(hide_all_values=hide)

    def get_egg_tags(self, server) -> list[str]:
        return [tag.slug for tag in server.egg.tags]

    def get_is_suspended(self, server) -> bool:
        return server.is_suspended()

    def get_is_installing(self, server) -> bool:
        return not server.is_installed()

    def get_is_transferring(self, server) -> bool:
        return server.active_transfer is not None

    def get_allocations(self, server):
        context = {**self.context, "server": server}
        if user_has_permission(self._user, server, "allocation.read"):
            queryset = server.allocations.all()
            return AllocationSerializer(queryset, many=True, context=context).data
        # Everyone with access may always see the primary allocation, but
        # without its notes.
        data = AllocationSerializer(server.allocation, context=context).data
        data["notes"] = None
        return [data]

    def get_variables(self, server):
        if not user_has_permission(self._user, server, "startup.read"):
            return None
        return EggVariableSerializer(
            [v for v in server.resolved_variables() if v.user_viewable],
            many=True,
        ).data


class ServerDetailSerializer(ServerSerializer):
    user_permissions = serializers.SerializerMethodField()

    class Meta(ServerSerializer.Meta):
        fields = ServerSerializer.Meta.fields + ["user_permissions"]

    def get_user_permissions(self, server) -> list[str]:
        return self._user.permissions_on(server)


class StatsSerializer(serializers.Serializer):
    """Live utilization, mapped from the Wings details payload."""

    current_state = serializers.CharField()
    is_suspended = serializers.BooleanField()
    resources = serializers.DictField()

    @classmethod
    def from_daemon(cls, payload: dict) -> dict:
        utilization = payload.get("utilization") or {}
        network = utilization.get("network") or {}
        serializer = cls(
            data={
                "current_state": payload.get("state") or "stopped",
                "is_suspended": payload.get("is_suspended", False),
                "resources": {
                    "memory_bytes": utilization.get("memory_bytes", 0),
                    "cpu_absolute": utilization.get("cpu_absolute", 0),
                    "disk_bytes": utilization.get("disk_bytes", 0),
                    "network_rx_bytes": network.get("rx_bytes", 0),
                    "network_tx_bytes": network.get("tx_bytes", 0),
                    "uptime": utilization.get("uptime", 0),
                },
            }
        )
        serializer.is_valid(raise_exception=True)
        return serializer.data


class FileObjectSerializer(serializers.Serializer):
    """A file entry as reported by Wings."""

    name = serializers.CharField(allow_null=True, default=None)
    mode = serializers.CharField(allow_null=True, default=None)
    mode_bits = serializers.CharField(allow_null=True, default=None)
    size = serializers.IntegerField(allow_null=True, default=None)
    is_file = serializers.BooleanField(source="file", default=True)
    is_symlink = serializers.BooleanField(source="symlink", default=False)
    mimetype = serializers.CharField(source="mime", default="application/octet-stream")
    created_at = serializers.CharField(source="created", allow_null=True, default=None)
    modified_at = serializers.CharField(source="modified", allow_null=True, default=None)


class BackupSerializer(serializers.ModelSerializer):
    ignored = serializers.CharField(
        write_only=True, required=False, allow_blank=True,
        help_text="Newline-separated ignore patterns.",
    )

    class Meta:
        model = Backup
        fields = [
            "uuid", "name", "is_successful", "is_locked", "ignored", "ignored_files",
            "checksum", "bytes", "created_at", "completed_at",
        ]
        read_only_fields = [
            "uuid", "is_successful", "ignored_files", "checksum", "bytes",
            "created_at", "completed_at",
        ]
        extra_kwargs = {"name": {"required": False}, "is_locked": {"required": False}}


class DatabaseSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="database", read_only=True)
    host = serializers.SerializerMethodField()
    connections_from = serializers.CharField(source="remote", read_only=True)
    password = serializers.SerializerMethodField()

    class Meta:
        model = Database
        fields = [
            "id", "name", "host", "username", "connections_from",
            "max_connections", "password",
        ]

    def get_host(self, database) -> dict:
        return {
            "address": database.database_host.host,
            "port": database.database_host.port,
        }

    def get_password(self, database) -> str | None:
        """Only present for users holding database.view_password (and always
        on the create/rotate responses, which force it via context)."""
        if not self.context.get("show_password"):
            return None
        return encrypter().decrypt(database.password)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not self.context.get("show_password"):
            del data["password"]
        return data


class TaskSerializer(serializers.ModelSerializer):
    action = serializers.ChoiceField(
        choices=[Task.ACTION_POWER, Task.ACTION_COMMAND, Task.ACTION_BACKUP]
    )
    payload = serializers.CharField(required=False, allow_blank=True, default="")
    time_offset = serializers.IntegerField(min_value=0, max_value=900, default=0)

    class Meta:
        model = Task
        fields = [
            "id", "sequence_id", "action", "payload", "time_offset",
            "is_queued", "continue_on_failure", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "sequence_id", "is_queued", "created_at", "updated_at"]

    def validate(self, attrs):
        action = attrs.get("action", getattr(self.instance, "action", None))
        payload = attrs.get("payload", getattr(self.instance, "payload", ""))
        if action != Task.ACTION_BACKUP and not payload:
            raise serializers.ValidationError({"payload": "A payload is required for this action."})
        if action == Task.ACTION_BACKUP:
            server = self.context["server"]
            if (server.backup_limit or 0) <= 0:
                raise serializers.ValidationError(
                    {"action": "A backup task cannot be created when the server's backup limit is 0."}
                )
        return attrs


class ScheduleSerializer(serializers.ModelSerializer):
    cron = serializers.SerializerMethodField()
    minute = serializers.CharField(source="cron_minute", write_only=True, default="*")
    hour = serializers.CharField(source="cron_hour", write_only=True, default="*")
    day_of_month = serializers.CharField(source="cron_day_of_month", write_only=True, default="*")
    month = serializers.CharField(source="cron_month", write_only=True, default="*")
    day_of_week = serializers.CharField(source="cron_day_of_week", write_only=True, default="*")
    tasks = TaskSerializer(many=True, read_only=True)

    class Meta:
        model = Schedule
        fields = [
            "id", "name", "cron", "minute", "hour", "day_of_month", "month",
            "day_of_week", "is_active", "is_processing", "only_when_online",
            "last_run_at", "next_run_at", "created_at", "updated_at", "tasks",
        ]
        read_only_fields = [
            "id", "is_processing", "last_run_at", "next_run_at",
            "created_at", "updated_at",
        ]
        extra_kwargs = {
            "is_active": {"required": False, "default": True},
            "only_when_online": {"required": False, "default": False},
        }

    def get_cron(self, schedule) -> dict:
        return {
            "minute": schedule.cron_minute,
            "hour": schedule.cron_hour,
            "day_of_month": schedule.cron_day_of_month,
            "month": schedule.cron_month,
            "day_of_week": schedule.cron_day_of_week,
        }

    def validate(self, attrs):
        current = self.instance
        expression = " ".join(
            [
                attrs.get("cron_minute", getattr(current, "cron_minute", "*")),
                attrs.get("cron_hour", getattr(current, "cron_hour", "*")),
                attrs.get("cron_day_of_month", getattr(current, "cron_day_of_month", "*")),
                attrs.get("cron_month", getattr(current, "cron_month", "*")),
                attrs.get("cron_day_of_week", getattr(current, "cron_day_of_week", "*")),
            ]
        )
        if not croniter.is_valid(expression):
            raise serializers.ValidationError({"cron": "The cron expression provided is not valid."})
        return attrs


class SubuserSerializer(serializers.ModelSerializer):
    user = UserSummarySerializer(read_only=True)
    email = serializers.EmailField(write_only=True, required=False)
    permissions = serializers.ListField(child=serializers.CharField())

    class Meta:
        model = Subuser
        fields = ["id", "user", "email", "permissions", "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_permissions(self, requested):
        valid = set(all_permission_keys())
        unknown = sorted(set(requested) - valid)
        if unknown:
            raise serializers.ValidationError(f"Unknown permission: {unknown[0]}")

        # A user may never grant permissions they do not hold themselves.
        request = self.context["request"]
        server = self.context["server"]
        held = request.user.permissions_on(server)
        if "*" not in held:
            missing = sorted(set(requested) - set(held))
            if missing:
                raise PermissionDenied(
                    "You may not assign permissions you do not hold yourself."
                )
        return sorted(set(requested) | {"websocket.connect"})

    def validate(self, attrs):
        if self.instance is None and not attrs.get("email"):
            raise serializers.ValidationError({"email": "This field is required."})
        return attrs

    def create(self, validated_data):
        from panel.api.exceptions import DisplayException

        server = self.context["server"]
        email = validated_data.pop("email").lower()

        user = User.objects.filter(email=email).first()
        if user is None:
            alphabet = string.ascii_lowercase + string.digits
            user = User.objects.create_user(
                username=email.split("@")[0] + "_" + "".join(secrets.choice(alphabet) for _ in range(6)),
                email=email,
                password=secrets.token_urlsafe(32),
            )

        if user.id == server.owner_id:
            raise DisplayException("You cannot assign the owner of a server as a subuser.")
        if server.subusers.filter(user=user).exists():
            raise DisplayException("A user with that email address is already assigned to this server.")

        return Subuser.objects.create(server=server, user=user, **validated_data)

    def update(self, instance, validated_data):
        validated_data.pop("email", None)
        return super().update(instance, validated_data)
