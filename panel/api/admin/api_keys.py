"""
/api/admin/api-keys — management of application (`ptla_`) keys, addressed by
identifier. The r_* values are a bitmask: 0 none, 1 read, 2 write, 3 both.
"""

import secrets
import string

from rest_framework import serializers, viewsets
from rest_framework.filters import SearchFilter

from panel.api.admin.mixins import AdminApiMixin
from panel.api.application.permissions import RESOURCES
from panel.core import activity
from panel.core.laravel import encrypter
from panel.core.models import ApiKey

ACL_FIELDS = [f"r_{resource}" for resource in RESOURCES] + ["r_nests"]


class AdminApiKeySerializer(serializers.ModelSerializer):
    description = serializers.CharField(
        source="memo", max_length=500, required=False, allow_blank=True, allow_null=True
    )
    secret_token = serializers.SerializerMethodField()

    class Meta:
        model = ApiKey
        fields = [
            "identifier", "description", "last_used_at", "created_at",
            "secret_token", *ACL_FIELDS,
        ]
        read_only_fields = ["identifier", "last_used_at", "created_at"]
        extra_kwargs = {
            field: {"required": False, "min_value": 0, "max_value": 3}
            for field in ACL_FIELDS
        }

    def get_secret_token(self, key) -> str | None:
        return getattr(key, "_secret_token", None)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data["secret_token"] is None:
            del data["secret_token"]
        return data

    def create(self, validated_data):
        secret = "".join(
            secrets.choice(string.ascii_letters + string.digits)
            for _ in range(ApiKey.KEY_LENGTH)
        )
        key = ApiKey.objects.create(
            user=self.context["request"].user,
            key_type=ApiKey.TYPE_APPLICATION,
            identifier=ApiKey.generate_identifier(ApiKey.TYPE_APPLICATION),
            token=encrypter().encrypt(secret),
            **validated_data,
        )
        key._secret_token = key.identifier + secret
        return key

    def update(self, instance, validated_data):
        # The r_* set is rewritten wholesale: omitted resources reset to 0.
        for field in ACL_FIELDS:
            setattr(instance, field, validated_data.get(field, 0))
        if "memo" in validated_data:
            instance.memo = validated_data["memo"]
        instance.save()
        return instance


class AdminApiKeyViewSet(AdminApiMixin, viewsets.ModelViewSet):
    serializer_class = AdminApiKeySerializer
    lookup_field = "identifier"
    filter_backends = [SearchFilter]
    search_fields = ["memo", "identifier"]
    http_method_names = ["get", "post", "put", "patch", "delete"]

    def get_queryset(self):
        # This surface manages application keys only.
        return ApiKey.objects.filter(key_type=ApiKey.TYPE_APPLICATION).order_by("id")

    def perform_create(self, serializer):
        key = serializer.save()
        activity.log_request(
            self.request, "admin:api-key.create", properties={"identifier": key.identifier}
        )

    def perform_update(self, serializer):
        key = serializer.save()
        activity.log_request(
            self.request, "admin:api-key.update", properties={"identifier": key.identifier}
        )

    def perform_destroy(self, key):
        identifier = key.identifier
        key.delete()
        activity.log_request(
            self.request, "admin:api-key.delete", properties={"identifier": identifier}
        )
