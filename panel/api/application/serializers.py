"""
Serializers for /api/application resources.
"""

import secrets

from rest_framework import serializers

from panel.core.laravel import encrypter
from panel.core.models import (
    Allocation,
    Database,
    Egg,
    EggVariable,
    Location,
    Node,
    Server,
    Tag,
    User,
)


class AdminUserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, min_length=8)
    two_factor_enabled = serializers.BooleanField(source="use_totp", read_only=True)
    first_name = serializers.CharField(
        source="name_first", required=False, allow_null=True, allow_blank=True
    )
    last_name = serializers.CharField(
        source="name_last", required=False, allow_null=True, allow_blank=True
    )

    class Meta:
        model = User
        fields = [
            "id", "external_id", "uuid", "username", "email", "first_name",
            "last_name", "language", "root_admin", "two_factor_enabled",
            "password", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "uuid", "created_at", "updated_at"]

    def validate_username(self, value):
        value = value.lower()
        queryset = User.objects.filter(username=value)
        if self.instance:
            queryset = queryset.exclude(id=self.instance.id)
        if queryset.exists():
            raise serializers.ValidationError("This username is already taken.")
        return value

    def validate_email(self, value):
        value = value.lower()
        queryset = User.objects.filter(email=value)
        if self.instance:
            queryset = queryset.exclude(id=self.instance.id)
        if queryset.exists():
            raise serializers.ValidationError("This email is already in use.")
        return value

    def create(self, validated_data):
        password = validated_data.pop("password", None) or secrets.token_urlsafe(24)
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        return user

    def update(self, instance, validated_data):
        password = validated_data.pop("password", None)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if password:
            instance.set_password(password)
        instance.save()
        return instance


class LocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Location
        fields = ["id", "short", "long", "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]


class AdminAllocationSerializer(serializers.ModelSerializer):
    assigned = serializers.SerializerMethodField()

    class Meta:
        model = Allocation
        fields = ["id", "ip", "ip_alias", "port", "notes", "server_id", "assigned"]
        read_only_fields = fields

    def get_assigned(self, allocation) -> bool:
        return allocation.server_id is not None


class AdminNodeSerializer(serializers.ModelSerializer):
    location_id = serializers.PrimaryKeyRelatedField(
        source="location", queryset=Location.objects.all()
    )
    allocated_resources = serializers.SerializerMethodField()

    class Meta:
        model = Node
        fields = [
            "id", "uuid", "public", "name", "description", "location_id",
            "fqdn", "scheme", "behind_proxy", "maintenance_mode",
            "memory", "memory_overallocate", "disk", "disk_overallocate",
            "upload_size", "daemon_listen", "daemon_sftp", "daemon_base",
            "allocated_resources", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "uuid", "created_at", "updated_at"]

    def get_allocated_resources(self, node) -> dict:
        from django.db.models import Sum

        totals = node.servers.aggregate(memory=Sum("memory"), disk=Sum("disk"))
        return {"memory": totals["memory"] or 0, "disk": totals["disk"] or 0}

    def validate_scheme(self, value):
        if value not in ("http", "https"):
            raise serializers.ValidationError("The scheme must be http or https.")
        return value

    def create(self, validated_data):
        validated_data["daemon_token_id"] = secrets.token_urlsafe(12)[:16]
        validated_data["daemon_token"] = encrypter().encrypt(secrets.token_urlsafe(48)[:64])
        return super().create(validated_data)


class AdminServerSerializer(serializers.ModelSerializer):
    identifier = serializers.CharField(source="uuid_short", read_only=True)
    suspended = serializers.SerializerMethodField()
    limits = serializers.SerializerMethodField()
    feature_limits = serializers.SerializerMethodField()
    user = serializers.IntegerField(source="owner_id", read_only=True)
    node = serializers.IntegerField(source="node_id", read_only=True)
    allocation = serializers.IntegerField(source="allocation_id", read_only=True)
    egg = serializers.IntegerField(source="egg_id", read_only=True)
    container = serializers.SerializerMethodField()

    class Meta:
        model = Server
        fields = [
            "id", "external_id", "uuid", "identifier", "name", "description",
            "status", "suspended", "limits", "feature_limits",
            "user", "node", "allocation", "egg", "container",
            "created_at", "updated_at",
        ]
        read_only_fields = fields

    def get_suspended(self, server) -> bool:
        return server.is_suspended()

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

    def get_container(self, server) -> dict:
        from panel.services.server_configuration import environment_for_server

        return {
            "startup_command": server.startup,
            "image": server.image,
            "installed": 1 if server.is_installed() else 0,
            "environment": environment_for_server(server),
            "skip_scripts": server.skip_scripts,
        }


class AdminEggVariableSerializer(serializers.ModelSerializer):
    class Meta:
        model = EggVariable
        fields = [
            "id", "egg_id", "name", "description", "env_variable",
            "default_value", "user_viewable", "user_editable", "rules",
            "sort_order", "created_at", "updated_at",
        ]


class AdminEggSerializer(serializers.ModelSerializer):
    docker_image = serializers.SerializerMethodField()
    config = serializers.SerializerMethodField()
    script = serializers.SerializerMethodField()
    tags = serializers.SerializerMethodField()
    variables = AdminEggVariableSerializer(many=True, read_only=True)

    class Meta:
        model = Egg
        fields = [
            "id", "uuid", "name", "author", "description",
            "docker_image", "docker_images", "config", "startup", "script",
            "tags", "variables", "created_at", "updated_at",
        ]

    def get_docker_image(self, egg) -> str:
        images = list((egg.docker_images or {}).values())
        return images[0] if images else ""

    def get_config(self, egg) -> dict:
        import json

        def decode(value):
            if value in (None, ""):
                return {}
            try:
                return json.loads(value)
            except (TypeError, ValueError):
                return {}

        return {
            "files": decode(egg.config_files),
            "startup": decode(egg.config_startup),
            "stop": egg.config_stop,
            "logs": decode(egg.config_logs),
            "file_denylist": egg.file_denylist,
            "extends": egg.config_from_id,
        }

    def get_script(self, egg) -> dict:
        return {
            "privileged": egg.script_is_privileged,
            "install": egg.script_install,
            "entry": egg.script_entry,
            "container": egg.script_container,
            "extends": egg.copy_script_from_id,
        }

    def get_tags(self, egg) -> list[str]:
        return [tag.slug for tag in egg.tags]


class TagSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tag
        fields = ["id", "name", "slug", "color", "legacy_nest_id", "created_at", "updated_at"]


class AdminDatabaseSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="database", read_only=True)
    host = serializers.SerializerMethodField()
    password = serializers.SerializerMethodField()

    class Meta:
        model = Database
        fields = [
            "id", "server_id", "database_host_id", "name", "username",
            "remote", "max_connections", "host", "password",
            "created_at", "updated_at",
        ]
        read_only_fields = fields

    def get_host(self, database) -> dict:
        return {
            "id": database.database_host_id,
            "address": database.database_host.host,
            "port": database.database_host.port,
        }

    def get_password(self, database) -> str | None:
        if not self.context.get("show_password"):
            return None
        return encrypter().decrypt(database.password)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not self.context.get("show_password"):
            del data["password"]
        return data
