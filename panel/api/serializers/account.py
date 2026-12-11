"""
Serializers for account-scoped resources: the account itself, email/password
updates, API keys, SSH keys, and activity logs.
"""

import base64
import hashlib
import ipaddress
import secrets
import string

from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from panel.api.exceptions import InvalidPasswordProvided
from panel.core.laravel import encrypter
from panel.core.models import ActivityLog, ApiKey, User, UserSSHKey


class AccountSerializer(serializers.ModelSerializer):
    first_name = serializers.CharField(source="name_first", allow_null=True, required=False)
    last_name = serializers.CharField(source="name_last", allow_null=True, required=False)
    admin = serializers.BooleanField(source="root_admin", read_only=True)

    class Meta:
        model = User
        fields = [
            "id", "uuid", "username", "email", "first_name", "last_name",
            "language", "admin", "avatar",
        ]
        read_only_fields = ["id", "uuid", "username", "email", "admin", "avatar"]


class UserSummarySerializer(serializers.ModelSerializer):
    """Compact user shape used for subusers and activity actors."""

    image = serializers.SerializerMethodField()
    two_factor_enabled = serializers.BooleanField(source="use_totp", read_only=True)

    class Meta:
        model = User
        fields = ["uuid", "username", "email", "image", "two_factor_enabled", "created_at"]

    def get_image(self, user) -> str:
        if user.avatar:
            return user.avatar
        digest = hashlib.md5(user.email.lower().encode()).hexdigest()
        return f"https://gravatar.com/avatar/{digest}"


class UpdateEmailSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=191)
    password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        user = self.context["request"].user
        # The password gate runs before the uniqueness check so this endpoint
        # cannot be used to probe which email addresses exist.
        if not user.check_password(attrs["password"]):
            raise InvalidPasswordProvided()

        email = attrs["email"].lower()
        if User.objects.filter(email=email).exclude(id=user.id).exists():
            raise serializers.ValidationError({"email": "This email is already in use."})
        attrs["email"] = email
        return attrs

    def save(self):
        user = self.context["request"].user
        user.email = self.validated_data["email"]
        user.save(update_fields=["email", "updated_at"])
        return user


class UpdatePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True)
    password = serializers.CharField(write_only=True)
    password_confirmation = serializers.CharField(write_only=True)

    def validate_password(self, value):
        validate_password(value, user=self.context["request"].user)
        return value

    def validate(self, attrs):
        if attrs["password"] != attrs["password_confirmation"]:
            raise serializers.ValidationError(
                {"password_confirmation": "The password confirmation does not match."}
            )
        if not self.context["request"].user.check_password(attrs["current_password"]):
            raise InvalidPasswordProvided()
        return attrs

    def save(self):
        user = self.context["request"].user
        user.set_password(self.validated_data["password"])
        user.save(update_fields=["password", "updated_at"])
        return user


class ApiKeySerializer(serializers.ModelSerializer):
    description = serializers.CharField(source="memo", max_length=500)
    allowed_ips = serializers.ListField(
        child=serializers.CharField(), required=False, allow_null=True, max_length=50
    )
    secret_token = serializers.SerializerMethodField()

    class Meta:
        model = ApiKey
        fields = [
            "identifier", "description", "allowed_ips",
            "last_used_at", "created_at", "secret_token",
        ]
        read_only_fields = ["identifier", "last_used_at", "created_at"]

    def get_secret_token(self, key) -> str | None:
        """The full plaintext token — present only on the create response."""
        return getattr(key, "_secret_token", None)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data["secret_token"] is None:
            del data["secret_token"]
        return data

    def validate_allowed_ips(self, value):
        if not value:
            return None
        for entry in value:
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError:
                raise serializers.ValidationError(f"{entry} is not a valid IP address or CIDR range.")
        return value

    def create(self, validated_data):
        user = self.context["request"].user
        alphabet = string.ascii_letters + string.digits
        secret = "".join(secrets.choice(alphabet) for _ in range(ApiKey.KEY_LENGTH))
        key = ApiKey.objects.create(
            user=user,
            key_type=ApiKey.TYPE_ACCOUNT,
            identifier=ApiKey.generate_identifier(ApiKey.TYPE_ACCOUNT),
            token=encrypter().encrypt(secret),
            **validated_data,
        )
        key._secret_token = key.identifier + secret
        return key


class SSHKeySerializer(serializers.ModelSerializer):
    public_key = serializers.CharField(max_length=16384)

    class Meta:
        model = UserSSHKey
        fields = ["id", "name", "fingerprint", "public_key", "created_at"]
        read_only_fields = ["id", "fingerprint", "created_at"]

    def validate_public_key(self, value):
        parts = value.strip().split()
        if len(parts) < 2 or not parts[0].startswith(("ssh-", "ecdsa-")):
            raise serializers.ValidationError("The public key provided is not valid.")
        try:
            blob = base64.b64decode(parts[1], validate=True)
        except Exception:
            raise serializers.ValidationError("The public key provided is not valid.")
        digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
        self._fingerprint = f"SHA256:{digest}"
        return value

    def validate(self, attrs):
        user = self.context["request"].user
        if user.ssh_keys.filter(
            fingerprint=self._fingerprint, deleted_at__isnull=True
        ).exists():
            raise serializers.ValidationError(
                {"public_key": "The public key provided already exists on your account."}
            )
        attrs["fingerprint"] = self._fingerprint
        attrs["user"] = user
        return attrs


class ActivityLogSerializer(serializers.ModelSerializer):
    actor = serializers.SerializerMethodField()
    is_api = serializers.SerializerMethodField()
    ip = serializers.SerializerMethodField()

    class Meta:
        model = ActivityLog
        fields = [
            "id", "batch", "event", "is_api", "ip",
            "description", "properties", "timestamp", "actor",
        ]

    def get_is_api(self, log) -> bool:
        return bool(log.api_key_id)

    def get_ip(self, log) -> str | None:
        """IPs are visible to admins and to the actor themselves."""
        viewer = self.context["request"].user
        if viewer.root_admin or log.actor_id == viewer.id:
            return log.ip
        return None

    def get_actor(self, log):
        actor = log.actor
        if actor is None:
            return None
        return UserSummarySerializer(actor, context=self.context).data
