"""
The Pterodactyl Panel domain models, PostgreSQL-first.

Feature-equivalent to the PHP panel's Eloquent models rather than
column-for-column identical: table names stay recognizable (``servers``,
``users``, ...) but columns are native Django/Postgres — real booleans,
``jsonb`` for JSON data, timezone-aware timestamps.

One MySQL behavior is reproduced deliberately: the legacy schema's
``utf8mb4_unicode_ci`` collation made username/email/tag-slug uniqueness
case-insensitive. Postgres compares case-sensitively, so those models
normalize to lowercase on save *and* carry ``Lower()`` functional unique
constraints, which keeps imported legacy data honest at the database level.
"""

import secrets
import uuid as uuid_module

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone


def generate_uuid() -> str:
    return str(uuid_module.uuid4())


class TimestampedModel(models.Model):
    """created_at / updated_at timestamps, set in save() rather than with
    auto_now so imported rows keep their original values (auto_now overrides
    explicit values even in bulk_create)."""

    created_at = models.DateTimeField(null=True, blank=True, editable=False)
    updated_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        now = timezone.now()
        if self._state.adding and self.created_at is None:
            self.created_at = now
        self.updated_at = now
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = set(update_fields) | {"updated_at"}
        super().save(*args, **kwargs)


class UserManager(BaseUserManager):
    def create_user(self, username, email, password=None, **extra):
        user = self.model(
            username=username.lower(),
            email=self.normalize_email(email),
            **extra,
        )
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, username, email, password=None, **extra):
        extra["root_admin"] = True
        return self.create_user(username, email, password, **extra)


class User(AbstractBaseUser, TimestampedModel):
    USER_LEVEL_USER = 0
    USER_LEVEL_ADMIN = 1

    external_id = models.CharField(max_length=191, null=True, blank=True, db_index=True)
    uuid = models.CharField(max_length=36, unique=True, default=generate_uuid)
    username = models.CharField(max_length=191, unique=True)
    email = models.EmailField(max_length=191, unique=True)
    name_first = models.CharField(max_length=191, null=True, blank=True)
    name_last = models.CharField(max_length=191, null=True, blank=True)
    password = models.TextField()
    remember_token = models.CharField(max_length=191, null=True, blank=True)
    language = models.CharField(max_length=5, default="en")
    root_admin = models.BooleanField(default=False)
    use_totp = models.BooleanField(default=False)
    totp_secret = models.TextField(null=True, blank=True)
    totp_authenticated_at = models.DateTimeField(null=True, blank=True)
    gravatar = models.BooleanField(default=True)
    avatar = models.CharField(max_length=191, null=True, blank=True)

    # The legacy schema has no last_login column; sessions carry that state.
    last_login = None

    USERNAME_FIELD = "username"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = ["email"]

    objects = UserManager()

    class Meta:
        db_table = "users"
        constraints = [
            # MySQL's utf8mb4_unicode_ci made these case-insensitively unique;
            # enforce the same contract on Postgres.
            models.UniqueConstraint(Lower("username"), name="users_username_ci_unique"),
            models.UniqueConstraint(Lower("email"), name="users_email_ci_unique"),
        ]

    def __str__(self):
        return self.username

    def save(self, *args, **kwargs):
        self.username = self.username.lower()
        self.email = self.email.lower()
        super().save(*args, **kwargs)

    # The legacy users table stores bare $2y$ bcrypt hashes with no Django
    # algorithm prefix, so password handling bypasses Django's hasher registry.
    def set_password(self, raw_password):
        from panel.core.laravel import hash_password

        self.password = hash_password(raw_password) if raw_password else ""
        self._password = raw_password

    def check_password(self, raw_password):
        from panel.core.laravel import verify_password

        return verify_password(raw_password, self.password)

    @property
    def name(self) -> str:
        return f"{self.name_first or ''} {self.name_last or ''}".strip()

    @property
    def is_active(self) -> bool:
        return True

    @property
    def is_staff(self) -> bool:
        return self.root_admin

    def accessible_servers(self):
        """Servers the user owns or can access as a subuser."""
        return Server.objects.filter(
            Q(owner=self) | Q(subusers__user=self)
        ).distinct()

    def permissions_on(self, server: "Server") -> list[str]:
        """
        The owner and root admins hold every permission; root admins also
        receive the admin websocket events. Anyone else holds what their
        subuser entry grants, if any.
        """
        if self.root_admin or self.id == server.owner_id:
            permissions = ["*"]
            if self.root_admin:
                permissions += [
                    "admin.websocket.errors",
                    "admin.websocket.install",
                    "admin.websocket.transfer",
                ]
            return permissions

        subuser = server.subusers.filter(user=self).first()
        return subuser.permissions if subuser else []


class RecoveryToken(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="recovery_tokens")
    token = models.CharField(max_length=191)
    created_at = models.DateTimeField(default=timezone.now, null=True)

    class Meta:
        db_table = "recovery_tokens"


class UserSSHKey(TimestampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="ssh_keys")
    name = models.CharField(max_length=191)
    fingerprint = models.CharField(max_length=191)
    public_key = models.TextField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "user_ssh_keys"
        base_manager_name = "objects"

    def soft_delete(self):
        self.deleted_at = timezone.now()
        self.save(update_fields=["deleted_at", "updated_at"])


class ApiKey(TimestampedModel):
    TYPE_NONE = 0
    TYPE_ACCOUNT = 1
    TYPE_APPLICATION = 2

    IDENTIFIER_LENGTH = 16
    KEY_LENGTH = 32

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="api_keys")
    key_type = models.PositiveSmallIntegerField(default=TYPE_NONE)
    identifier = models.CharField(max_length=16, unique=True, null=True)
    token = models.TextField()
    allowed_ips = models.JSONField(null=True, blank=True)
    memo = models.TextField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    # Legacy admin ACL columns (application API keys).
    r_servers = models.PositiveSmallIntegerField(default=0)
    r_nodes = models.PositiveSmallIntegerField(default=0)
    r_allocations = models.PositiveSmallIntegerField(default=0)
    r_users = models.PositiveSmallIntegerField(default=0)
    r_locations = models.PositiveSmallIntegerField(default=0)
    r_nests = models.PositiveSmallIntegerField(default=0)
    r_eggs = models.PositiveSmallIntegerField(default=0)
    r_database_hosts = models.PositiveSmallIntegerField(default=0)
    r_server_databases = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "api_keys"

    @staticmethod
    def prefix_for_type(key_type: int) -> str:
        if key_type == ApiKey.TYPE_ACCOUNT:
            return "ptlc_"
        if key_type == ApiKey.TYPE_APPLICATION:
            return "ptla_"
        raise ValueError(f"Unsupported API key type [{key_type}].")

    @classmethod
    def generate_identifier(cls, key_type: int) -> str:
        prefix = cls.prefix_for_type(key_type)
        alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        random_part = "".join(
            secrets.choice(alphabet) for _ in range(cls.IDENTIFIER_LENGTH - len(prefix))
        )
        return prefix + random_part


class Setting(models.Model):
    key = models.CharField(max_length=191, unique=True)
    value = models.TextField()

    class Meta:
        db_table = "settings"


class Location(TimestampedModel):
    short = models.CharField(max_length=191, unique=True)
    long = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "locations"

    def __str__(self):
        return self.short


class Node(TimestampedModel):
    uuid = models.CharField(max_length=36, unique=True, default=generate_uuid)
    public = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(max_length=191)
    description = models.TextField(null=True, blank=True)
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="nodes")
    fqdn = models.CharField(max_length=191)
    scheme = models.CharField(max_length=191, default="https")
    behind_proxy = models.BooleanField(default=False)
    maintenance_mode = models.BooleanField(default=False)
    memory = models.PositiveIntegerField()
    memory_overallocate = models.IntegerField(default=0)
    disk = models.PositiveIntegerField()
    disk_overallocate = models.IntegerField(default=0)
    upload_size = models.PositiveIntegerField(default=100)
    daemon_token_id = models.CharField(max_length=16, unique=True)
    daemon_token = models.TextField()
    daemon_listen = models.PositiveSmallIntegerField(default=8080)
    daemon_sftp = models.PositiveSmallIntegerField(default=2022)
    daemon_base = models.CharField(max_length=191, default="/var/lib/pterodactyl/volumes")

    class Meta:
        db_table = "nodes"

    def __str__(self):
        return self.name

    def is_under_maintenance(self) -> bool:
        return self.maintenance_mode

    @property
    def connection_address(self) -> str:
        return f"{self.scheme}://{self.fqdn}:{self.daemon_listen}"


class DatabaseHost(TimestampedModel):
    name = models.CharField(max_length=191)
    host = models.CharField(max_length=191)
    port = models.PositiveIntegerField()
    username = models.CharField(max_length=191)
    password = models.TextField()  # Laravel-encrypted
    max_databases = models.PositiveIntegerField(null=True, blank=True)
    node = models.ForeignKey(
        Node, null=True, blank=True, on_delete=models.SET_NULL, related_name="database_hosts"
    )

    class Meta:
        db_table = "database_hosts"


class Tag(TimestampedModel):
    name = models.CharField(max_length=191)
    slug = models.CharField(max_length=191, unique=True)
    color = models.CharField(max_length=32, null=True, blank=True)
    legacy_nest_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)

    class Meta:
        db_table = "tags"
        constraints = [
            # Feature gating folds slugs case-insensitively, as MySQL's
            # collation used to guarantee.
            models.UniqueConstraint(Lower("slug"), name="tags_slug_ci_unique"),
        ]

    def __str__(self):
        return self.slug


class Taggable(models.Model):
    """Polymorphic pivot attaching tags to nodes and eggs.

    ``taggable_type`` stores the morph-map alias ("node" / "egg").
    """

    KIND_EGG = "egg"
    KIND_DEPLOYMENT = "deployment"

    tag = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name="taggables")
    kind = models.CharField(max_length=20, default=KIND_EGG)
    taggable_type = models.CharField(max_length=50)
    taggable_id = models.PositiveIntegerField()

    class Meta:
        db_table = "taggables"
        constraints = [
            models.UniqueConstraint(
                fields=["tag", "taggable_type", "taggable_id"], name="taggables_primary"
            )
        ]
        indexes = [
            models.Index(fields=["taggable_type", "taggable_id"], name="taggables_taggable_idx")
        ]


class Mount(models.Model):
    uuid = models.CharField(max_length=36, unique=True, default=generate_uuid)
    name = models.CharField(max_length=191, unique=True)
    description = models.TextField(null=True, blank=True)
    source = models.CharField(max_length=191)
    target = models.CharField(max_length=191)
    read_only = models.BooleanField()
    user_mountable = models.BooleanField()

    nodes = models.ManyToManyField(Node, db_table="mount_node", related_name="mounts")

    class Meta:
        db_table = "mounts"


class Egg(TimestampedModel):
    uuid = models.CharField(max_length=36, unique=True, default=generate_uuid)
    # Legacy nest grouping; tags carry the grouping in 2.x.
    nest_id = models.PositiveIntegerField(null=True, blank=True)
    author = models.CharField(max_length=191)
    name = models.CharField(max_length=191)
    description = models.TextField(null=True, blank=True)
    features = models.JSONField(null=True, blank=True)
    docker_images = models.JSONField(null=True, blank=True)
    file_denylist = models.JSONField(null=True, blank=True)
    update_url = models.TextField(null=True, blank=True)
    config_files = models.TextField(null=True, blank=True)
    config_startup = models.TextField(null=True, blank=True)
    config_logs = models.TextField(null=True, blank=True)
    config_stop = models.CharField(max_length=191, null=True, blank=True)
    config_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="config_children",
    )
    startup = models.TextField(null=True, blank=True)
    script_container = models.CharField(max_length=191, default="alpine:3.4")
    copy_script_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="script_children",
    )
    script_entry = models.CharField(max_length=191, default="ash")
    script_is_privileged = models.BooleanField(default=True)
    script_install = models.TextField(null=True, blank=True)
    force_outgoing_ip = models.BooleanField(default=False)

    mounts = models.ManyToManyField(Mount, db_table="egg_mount", related_name="eggs")

    class Meta:
        db_table = "eggs"

    def __str__(self):
        return self.name

    @property
    def tags(self):
        return Tag.objects.filter(
            taggables__taggable_type="egg", taggables__taggable_id=self.id
        )

    @property
    def inherited_config_stop(self):
        if self.config_stop is not None or self.config_from_id is None:
            return self.config_stop
        return self.config_from.inherited_config_stop


class EggVariable(TimestampedModel):
    egg = models.ForeignKey(Egg, on_delete=models.CASCADE, related_name="variables")
    name = models.CharField(max_length=191)
    description = models.TextField()
    env_variable = models.CharField(max_length=191)
    default_value = models.TextField()
    user_viewable = models.BooleanField()
    user_editable = models.BooleanField()
    rules = models.TextField(null=True, blank=True)
    sort_order = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = "egg_variables"
        ordering = ["sort_order", "id"]


class Allocation(TimestampedModel):
    node = models.ForeignKey(Node, on_delete=models.CASCADE, related_name="allocations")
    ip = models.CharField(max_length=191)
    ip_alias = models.TextField(null=True, blank=True)
    port = models.PositiveIntegerField()
    server = models.ForeignKey(
        "Server", null=True, blank=True, on_delete=models.SET_NULL, related_name="allocations"
    )
    notes = models.CharField(max_length=191, null=True, blank=True)

    class Meta:
        db_table = "allocations"
        constraints = [
            models.UniqueConstraint(
                fields=["node", "ip", "port"], name="allocations_node_id_ip_port_unique"
            )
        ]

    @property
    def alias(self) -> str:
        return self.ip_alias or self.ip

    @property
    def has_alias(self) -> bool:
        return self.ip_alias is not None


class Server(TimestampedModel):
    STATUS_INSTALLING = "installing"
    STATUS_INSTALL_FAILED = "install_failed"
    STATUS_REINSTALL_FAILED = "reinstall_failed"
    STATUS_SUSPENDED = "suspended"
    STATUS_RESTORING_BACKUP = "restoring_backup"

    external_id = models.CharField(max_length=191, unique=True, null=True, blank=True)
    uuid = models.CharField(max_length=36, unique=True, default=generate_uuid)
    uuid_short = models.CharField(max_length=8, unique=True)
    node = models.ForeignKey(Node, on_delete=models.PROTECT, related_name="servers")
    name = models.CharField(max_length=191)
    description = models.TextField(blank=True, default="")
    status = models.CharField(max_length=191, null=True, blank=True, default=STATUS_INSTALLING)
    skip_scripts = models.BooleanField(default=False)
    owner = models.ForeignKey(User, on_delete=models.PROTECT, related_name="servers")
    memory = models.PositiveIntegerField()
    swap = models.IntegerField()
    disk = models.PositiveIntegerField()
    io = models.PositiveIntegerField()
    cpu = models.PositiveIntegerField()
    threads = models.CharField(max_length=191, null=True, blank=True)
    oom_disabled = models.BooleanField(default=True)
    allocation = models.OneToOneField(
        Allocation, on_delete=models.PROTECT, related_name="primary_for"
    )
    # Legacy nest grouping; no FK since 2.x relaxed the column.
    nest_id = models.PositiveIntegerField(null=True, blank=True)
    egg = models.ForeignKey(Egg, on_delete=models.PROTECT, related_name="servers")
    startup = models.TextField()
    image = models.CharField(max_length=191)
    allocation_limit = models.PositiveIntegerField(null=True, blank=True)
    database_limit = models.PositiveIntegerField(null=True, blank=True, default=0)
    backup_limit = models.PositiveIntegerField(default=0)
    installed_at = models.DateTimeField(null=True, blank=True)

    mounts = models.ManyToManyField(Mount, db_table="mount_server", related_name="servers")

    class Meta:
        db_table = "servers"

    def __str__(self):
        return self.name

    def is_installed(self) -> bool:
        return self.status not in (self.STATUS_INSTALLING, self.STATUS_INSTALL_FAILED)

    def is_suspended(self) -> bool:
        return self.status == self.STATUS_SUSPENDED

    @property
    def active_transfer(self):
        return self.transfers.filter(successful__isnull=True).order_by("-id").first()

    def validate_current_state(self):
        """Raise if the server is in a state that blocks user access."""
        from panel.api.exceptions import ServerStateConflict

        if (
            self.is_suspended()
            or self.node.is_under_maintenance()
            or not self.is_installed()
            or self.status == self.STATUS_RESTORING_BACKUP
            or self.active_transfer is not None
        ):
            raise ServerStateConflict(self)

    def resolved_variables(self):
        """The egg's variables annotated with this server's override values."""
        overrides = {
            sv.variable_id: sv.variable_value for sv in self.server_variables.all()
        }
        variables = list(self.egg.variables.all())
        for variable in variables:
            variable.server_value = overrides.get(variable.id)
        return variables

    def startup_command(self, hide_all_values: bool = False) -> str:
        """The startup command with its variables filled in."""
        allocation = self.allocation
        replacements = {
            "{{SERVER_MEMORY}}": str(self.memory),
            "{{SERVER_IP}}": allocation.ip,
            "{{SERVER_PORT}}": str(allocation.port),
        }
        for variable in self.resolved_variables():
            if variable.user_viewable and not hide_all_values:
                value = variable.server_value
                if value is None:
                    value = variable.default_value
            else:
                value = "[hidden]"
            replacements["{{" + variable.env_variable + "}}"] = str(value)

        command = self.startup
        for find, replace in replacements.items():
            command = command.replace(find, replace)
        return command


class ServerVariable(TimestampedModel):
    server = models.ForeignKey(
        Server, null=True, on_delete=models.CASCADE, related_name="server_variables"
    )
    variable = models.ForeignKey(
        EggVariable, on_delete=models.CASCADE, related_name="server_values"
    )
    variable_value = models.TextField()

    class Meta:
        db_table = "server_variables"


class Subuser(TimestampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="subuser_of")
    server = models.ForeignKey(Server, on_delete=models.CASCADE, related_name="subusers")
    permissions = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = "subusers"
        constraints = [
            models.UniqueConstraint(
                fields=["server", "user"], name="subusers_server_id_user_id_unique"
            )
        ]


class Schedule(TimestampedModel):
    server = models.ForeignKey(Server, on_delete=models.CASCADE, related_name="schedules")
    name = models.CharField(max_length=191)
    cron_day_of_week = models.CharField(max_length=191)
    cron_month = models.CharField(max_length=191)
    cron_day_of_month = models.CharField(max_length=191)
    cron_hour = models.CharField(max_length=191)
    cron_minute = models.CharField(max_length=191)
    is_active = models.BooleanField()
    is_processing = models.BooleanField(default=False)
    only_when_online = models.BooleanField(default=False)
    last_run_at = models.DateTimeField(null=True, blank=True)
    next_run_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "schedules"

    @property
    def cron_expression(self) -> str:
        return " ".join(
            [
                self.cron_minute,
                self.cron_hour,
                self.cron_day_of_month,
                self.cron_month,
                self.cron_day_of_week,
            ]
        )


class Task(TimestampedModel):
    ACTION_POWER = "power"
    ACTION_COMMAND = "command"
    ACTION_BACKUP = "backup"

    schedule = models.ForeignKey(Schedule, on_delete=models.CASCADE, related_name="tasks")
    sequence_id = models.PositiveIntegerField()
    action = models.CharField(max_length=191)
    payload = models.TextField()
    time_offset = models.PositiveIntegerField()
    is_queued = models.BooleanField(default=False)
    continue_on_failure = models.BooleanField(default=False)

    class Meta:
        db_table = "tasks"
        indexes = [
            models.Index(fields=["schedule", "sequence_id"], name="tasks_schedule_sequence_idx")
        ]
        ordering = ["sequence_id"]


class Database(TimestampedModel):
    server = models.ForeignKey(Server, on_delete=models.PROTECT, related_name="databases")
    database_host = models.ForeignKey(
        DatabaseHost, on_delete=models.PROTECT, related_name="databases"
    )
    database = models.CharField(max_length=191)
    username = models.CharField(max_length=191)
    remote = models.CharField(max_length=191, default="%")
    password = models.TextField()  # Laravel-encrypted
    max_connections = models.IntegerField(null=True, blank=True, default=0)

    class Meta:
        db_table = "databases"
        constraints = [
            models.UniqueConstraint(
                fields=["database_host", "username"],
                name="databases_host_username_unique",
            ),
            models.UniqueConstraint(
                fields=["database_host", "server", "database"],
                name="databases_host_server_database_unique",
            ),
        ]


class Backup(TimestampedModel):
    ADAPTER_WINGS = "wings"
    ADAPTER_AWS_S3 = "s3"

    server = models.ForeignKey(Server, on_delete=models.CASCADE, related_name="backups")
    uuid = models.CharField(max_length=36, unique=True, default=generate_uuid)
    upload_id = models.TextField(null=True, blank=True)
    is_successful = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=False)
    name = models.CharField(max_length=191)
    ignored_files = models.JSONField(default=list)
    disk = models.CharField(max_length=191)
    checksum = models.CharField(max_length=191, null=True, blank=True)
    bytes = models.PositiveBigIntegerField(default=0)
    completed_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "backups"

    def soft_delete(self):
        self.deleted_at = timezone.now()
        self.save(update_fields=["deleted_at", "updated_at"])


class ServerTransfer(TimestampedModel):
    server = models.ForeignKey(Server, on_delete=models.CASCADE, related_name="transfers")
    successful = models.BooleanField(null=True)
    old_node = models.PositiveIntegerField()
    new_node = models.PositiveIntegerField()
    old_allocation = models.PositiveIntegerField()
    new_allocation = models.PositiveIntegerField()
    old_additional_allocations = models.JSONField(null=True, blank=True)
    new_additional_allocations = models.JSONField(null=True, blank=True)
    archived = models.BooleanField(default=False)

    class Meta:
        db_table = "server_transfers"


class ActivityLog(models.Model):
    batch = models.CharField(max_length=36, null=True, blank=True)
    event = models.CharField(max_length=191, db_index=True)
    ip = models.CharField(max_length=191)
    description = models.TextField(null=True, blank=True)
    actor_type = models.CharField(max_length=191, null=True, blank=True)
    actor_id = models.PositiveBigIntegerField(null=True, blank=True)
    api_key = models.ForeignKey(
        ApiKey, null=True, blank=True, on_delete=models.DO_NOTHING,
        db_constraint=False, related_name="+",
    )
    properties = models.JSONField(default=dict)
    timestamp = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "activity_logs"
        indexes = [
            models.Index(fields=["actor_type", "actor_id"], name="activity_logs_actor_idx")
        ]

    @property
    def actor(self):
        if self.actor_type == "user" and self.actor_id:
            return User.objects.filter(id=self.actor_id).first()
        return None


class ActivityLogSubject(models.Model):
    activity_log = models.ForeignKey(
        ActivityLog, on_delete=models.CASCADE, related_name="subjects"
    )
    subject_type = models.CharField(max_length=191)
    subject_id = models.PositiveBigIntegerField()

    class Meta:
        db_table = "activity_log_subjects"
        indexes = [
            models.Index(
                fields=["subject_type", "subject_id"], name="activity_subjects_subject_idx"
            )
        ]


class Extension(TimestampedModel):
    identifier = models.CharField(max_length=48, unique=True)
    version = models.CharField(max_length=64)
    enabled = models.BooleanField(default=False)
    error = models.TextField(null=True, blank=True)
    error_phase = models.CharField(max_length=20, null=True, blank=True)
    errored_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "extensions"


class ExtensionSetting(TimestampedModel):
    extension = models.CharField(max_length=48)
    key = models.CharField(max_length=191)
    value = models.JSONField(null=True, blank=True)
    scope = models.CharField(max_length=64, default="global")
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    server = models.ForeignKey(Server, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    node = models.ForeignKey(Node, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    egg = models.ForeignKey(Egg, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    mount = models.ForeignKey(Mount, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    database_host = models.ForeignKey(DatabaseHost, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    is_secret = models.BooleanField(default=False)

    class Meta:
        db_table = "extension_settings"
        constraints = [
            models.UniqueConstraint(
                fields=["extension", "scope", "key"],
                name="extension_settings_ext_scope_key_unique",
            )
        ]
