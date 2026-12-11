"""
/api/client/account: the account itself, email/password updates, 2FA, API
keys, SSH keys, and account activity.
"""

from django.db.models import Q
from django.utils import timezone
from rest_framework import generics, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from panel.api.client.mixins import ClientApiMixin
from panel.api.exceptions import DisplayException, InvalidPasswordProvided
from panel.api.pagination import ActivityPagination
from panel.api.serializers.account import (
    AccountSerializer,
    ActivityLogSerializer,
    ApiKeySerializer,
    SSHKeySerializer,
    UpdateEmailSerializer,
    UpdatePasswordSerializer,
)
from panel.api.throttling import AccountEmailThrottle
from panel.core import activity
from panel.core.models import ActivityLog, ApiKey, User
from panel.services import two_factor

MAX_API_KEYS = 25


class AccountView(ClientApiMixin, generics.RetrieveUpdateAPIView):
    serializer_class = AccountSerializer

    def get_object(self):
        return self.request.user


class UpdateEmailView(ClientApiMixin, generics.GenericAPIView):
    serializer_class = UpdateEmailSerializer
    throttle_classes = [AccountEmailThrottle]

    def put(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        old_email = request.user.email
        serializer.save()
        activity.log_request(
            request, "user:account.email-changed",
            subjects=[request.user],
            properties={"old": old_email, "new": request.user.email},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class UpdatePasswordView(ClientApiMixin, generics.GenericAPIView):
    serializer_class = UpdatePasswordSerializer

    def put(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        activity.log_request(request, "user:account.password-changed", subjects=[request.user])
        return Response(status=status.HTTP_204_NO_CONTENT)


AVATAR_MAX_BYTES = 10 * 1024 * 1024
AVATAR_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/avif": ".avif",
    "image/svg+xml": ".svg",
}


class AvatarView(ClientApiMixin, APIView):
    def post(self, request):
        from django.conf import settings
        from django.core.files.storage import default_storage
        from rest_framework.exceptions import ValidationError

        upload = request.FILES.get("avatar")
        if upload is None:
            raise ValidationError({"avatar": ["An avatar file is required."]})
        if upload.size > AVATAR_MAX_BYTES:
            raise ValidationError({"avatar": ["The avatar may not be larger than 10 MiB."]})
        extension = AVATAR_TYPES.get(upload.content_type)
        if extension is None:
            raise ValidationError({"avatar": ["Unsupported image type."]})

        self._delete_current(request.user)
        name = default_storage.save(f"avatars/{request.user.uuid}{extension}", upload)
        request.user.avatar = settings.MEDIA_URL + name
        request.user.save(update_fields=["avatar", "updated_at"])
        activity.log_request(request, "user:account.avatar-changed", subjects=[request.user])
        return Response(AccountSerializer(request.user).data)

    def delete(self, request):
        self._delete_current(request.user)
        request.user.avatar = None
        request.user.save(update_fields=["avatar", "updated_at"])
        activity.log_request(request, "user:account.avatar-deleted", subjects=[request.user])
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _delete_current(self, user):
        from django.conf import settings
        from django.core.files.storage import default_storage

        if user.avatar and user.avatar.startswith(settings.MEDIA_URL):
            default_storage.delete(user.avatar[len(settings.MEDIA_URL):])


class TwoFactorView(ClientApiMixin, APIView):
    def get(self, request):
        if request.user.use_totp:
            raise DisplayException(
                "Two-factor authentication is already enabled on this account."
            )
        return Response(two_factor.setup(request.user))

    def post(self, request):
        password = request.data.get("password")
        if not isinstance(password, str) or not request.user.check_password(password):
            raise InvalidPasswordProvided()

        code = request.data.get("code", "")
        try:
            tokens = two_factor.toggle(request.user, str(code), state=True)
        except two_factor.TwoFactorTokenInvalid:
            raise DisplayException("The token provided is not valid.")

        activity.log_request(request, "user:two-factor.create", subjects=[request.user])
        return Response({"recovery_tokens": tokens})


class TwoFactorDisableView(ClientApiMixin, APIView):
    def post(self, request):
        password = request.data.get("password")
        if not isinstance(password, str) or not request.user.check_password(password):
            raise InvalidPasswordProvided()

        two_factor.disable(request.user)
        activity.log_request(request, "user:two-factor.delete", subjects=[request.user])
        return Response(status=status.HTTP_204_NO_CONTENT)


class ApiKeyViewSet(
    ClientApiMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = ApiKeySerializer
    lookup_field = "identifier"
    pagination_class = None

    def get_queryset(self):
        return self.request.user.api_keys.filter(key_type=ApiKey.TYPE_ACCOUNT)

    def perform_create(self, serializer):
        if self.get_queryset().count() >= MAX_API_KEYS:
            raise DisplayException(
                "You have reached the account limit for number of API keys."
            )
        key = serializer.save()
        activity.log_request(
            self.request, "user:api-key.create",
            subjects=[self.request.user], properties={"identifier": key.identifier},
        )

    def perform_destroy(self, instance):
        identifier = instance.identifier
        instance.delete()
        activity.log_request(
            self.request, "user:api-key.delete",
            subjects=[self.request.user], properties={"identifier": identifier},
        )


class SSHKeyViewSet(
    ClientApiMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = SSHKeySerializer
    pagination_class = None

    def get_queryset(self):
        return self.request.user.ssh_keys.filter(deleted_at__isnull=True)

    def perform_create(self, serializer):
        key = serializer.save()
        activity.log_request(
            self.request, "user:ssh-key.create",
            subjects=[self.request.user], properties={"fingerprint": key.fingerprint},
        )

    def perform_destroy(self, instance):
        instance.deleted_at = timezone.now()
        instance.save(update_fields=["deleted_at", "updated_at"])
        activity.log_request(
            self.request, "user:ssh-key.delete",
            subjects=[self.request.user], properties={"fingerprint": instance.fingerprint},
        )


def user_activity_queryset(user):
    return (
        ActivityLog.objects.filter(
            Q(actor_type="user", actor_id=user.id)
            | Q(subjects__subject_type="user", subjects__subject_id=user.id)
        )
        .distinct()
        .order_by("-timestamp")
    )


def activity_facets(queryset):
    events = sorted(set(queryset.values_list("event", flat=True)))
    actor_ids = set(
        queryset.filter(actor_type="user", actor_id__isnull=False).values_list(
            "actor_id", flat=True
        )
    )
    users = [
        {"id": u.id, "username": u.username, "email": u.email}
        for u in User.objects.filter(id__in=actor_ids).order_by("username")
    ]
    return {"events": events, "users": users}


class AccountActivityViewSet(ClientApiMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = ActivityLogSerializer
    pagination_class = ActivityPagination

    def get_queryset(self):
        queryset = user_activity_queryset(self.request.user)
        event = self.request.query_params.get("event")
        if event:
            queryset = queryset.filter(event__icontains=event)
        return queryset

    @action(detail=False, methods=["get"])
    def filters(self, request):
        return Response(activity_facets(user_activity_queryset(request.user)))
