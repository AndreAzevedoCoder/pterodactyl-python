"""
/api/admin/settings — the persistent panel settings store.

Values live in the ``settings`` table under ``settings::<colon:key>`` keys
(the same key format the PHP panel used, so imported rows keep working). The
SMTP password is encrypted at rest and never returned.
"""

from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from panel.api.admin.mixins import AdminApiMixin
from panel.core import activity
from panel.core.laravel import DecryptException, encrypter
from panel.core.models import Setting

PREFIX = "settings::"
SMTP_PASSWORD_KEY = "mail:mailers:smtp:password"
CLEAR_PASSWORD_SENTINEL = "!e"

DEFAULTS = {
    "app:name": "Pterodactyl",
    "app:locale": "en",
    "pterodactyl:auth:2fa_required": "0",
    "pterodactyl:client_features:avatars:enabled": "true",
    "mail:mailers:smtp:host": "",
    "mail:mailers:smtp:port": "587",
    "mail:mailers:smtp:encryption": "tls",
    "mail:mailers:smtp:username": "",
    "mail:from:address": "",
    "mail:from:name": "",
    "pterodactyl:guzzle:timeout": "15",
    "pterodactyl:guzzle:connect_timeout": "5",
    "pterodactyl:client_features:allocations:enabled": "false",
    "pterodactyl:client_features:allocations:range_start": "",
    "pterodactyl:client_features:allocations:range_end": "",
}


def get_setting(key: str) -> str:
    row = Setting.objects.filter(key=PREFIX + key).first()
    if row is None:
        return DEFAULTS.get(key, "")
    return row.value


def put_setting(key: str, value):
    Setting.objects.update_or_create(
        key=PREFIX + key, defaults={"value": "" if value is None else str(value)}
    )


def get_smtp_password() -> str:
    """Decrypted SMTP password for the mailer; '' when unset."""
    stored = get_setting(SMTP_PASSWORD_KEY)
    if not stored:
        return ""
    try:
        return encrypter().decrypt(stored)
    except DecryptException:
        return ""


class SettingsView(AdminApiMixin, APIView):
    def get(self, request):
        return Response(
            {
                "general": {
                    "name": get_setting("app:name"),
                    "default_locale": get_setting("app:locale"),
                    "required_2fa": int(get_setting("pterodactyl:auth:2fa_required") or 0),
                    "user_avatars_enabled": get_setting(
                        "pterodactyl:client_features:avatars:enabled"
                    ) == "true",
                },
                "mail": {
                    "host": get_setting("mail:mailers:smtp:host"),
                    "port": int(get_setting("mail:mailers:smtp:port") or 587),
                    "encryption": get_setting("mail:mailers:smtp:encryption") or None,
                    "username": get_setting("mail:mailers:smtp:username"),
                    "password": "",  # never returned
                    "from_address": get_setting("mail:from:address"),
                    "from_name": get_setting("mail:from:name"),
                },
                "advanced": {
                    "daemon_timeout": int(get_setting("pterodactyl:guzzle:timeout") or 15),
                    "daemon_connect_timeout": int(
                        get_setting("pterodactyl:guzzle:connect_timeout") or 5
                    ),
                    "client_allocations_enabled": get_setting(
                        "pterodactyl:client_features:allocations:enabled"
                    ) == "true",
                    "client_allocations_range_start": get_setting(
                        "pterodactyl:client_features:allocations:range_start"
                    ) or None,
                    "client_allocations_range_end": get_setting(
                        "pterodactyl:client_features:allocations:range_end"
                    ) or None,
                },
            }
        )


class GeneralSettingsView(AdminApiMixin, APIView):
    def put(self, request):
        class Input(serializers.Serializer):
            name = serializers.CharField(max_length=191)
            default_locale = serializers.CharField(max_length=5, default="en")
            required_2fa = serializers.ChoiceField(choices=[0, 1, 2], default=0)
            user_avatars_enabled = serializers.BooleanField(default=True)

        serializer = Input(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        put_setting("app:name", data["name"])
        put_setting("app:locale", data["default_locale"])
        put_setting("pterodactyl:auth:2fa_required", data["required_2fa"])
        put_setting(
            "pterodactyl:client_features:avatars:enabled",
            "true" if data["user_avatars_enabled"] else "false",
        )
        activity.log_request(request, "admin:settings.general")
        return Response(status=204)


class MailSettingsView(AdminApiMixin, APIView):
    def put(self, request):
        class Input(serializers.Serializer):
            host = serializers.CharField()
            port = serializers.IntegerField(min_value=1, max_value=65535)
            encryption = serializers.ChoiceField(
                choices=["tls", "ssl"], allow_null=True, required=False, default=None
            )
            username = serializers.CharField(
                required=False, allow_blank=True, allow_null=True, max_length=191
            )
            password = serializers.CharField(
                required=False, allow_blank=True, allow_null=True, max_length=191
            )
            from_address = serializers.EmailField()
            from_name = serializers.CharField(
                required=False, allow_blank=True, allow_null=True, max_length=191
            )

        serializer = Input(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        put_setting("mail:mailers:smtp:host", data["host"])
        put_setting("mail:mailers:smtp:port", data["port"])
        put_setting("mail:mailers:smtp:encryption", data.get("encryption") or "")
        put_setting("mail:mailers:smtp:username", data.get("username") or "")
        put_setting("mail:from:address", data["from_address"])
        put_setting("mail:from:name", data.get("from_name") or "")

        password = data.get("password")
        if password == CLEAR_PASSWORD_SENTINEL:
            put_setting(SMTP_PASSWORD_KEY, "")
        elif password:
            # Blank keeps the stored password; non-blank is encrypted at rest.
            put_setting(SMTP_PASSWORD_KEY, encrypter().encrypt(password))

        activity.log_request(request, "admin:settings.mail")
        return Response(status=204)


class AdvancedSettingsView(AdminApiMixin, APIView):
    def put(self, request):
        class Input(serializers.Serializer):
            daemon_timeout = serializers.IntegerField(min_value=1, max_value=60, default=15)
            daemon_connect_timeout = serializers.IntegerField(
                min_value=1, max_value=60, default=5
            )
            client_allocations_enabled = serializers.BooleanField(default=False)
            client_allocations_range_start = serializers.IntegerField(
                min_value=1024, max_value=65535, required=False, allow_null=True
            )
            client_allocations_range_end = serializers.IntegerField(
                min_value=1024, max_value=65535, required=False, allow_null=True
            )

            def validate(self, attrs):
                if attrs["client_allocations_enabled"]:
                    start = attrs.get("client_allocations_range_start")
                    end = attrs.get("client_allocations_range_end")
                    if not start or not end or end <= start:
                        raise serializers.ValidationError(
                            {"client_allocations_range_end": [
                                "An ascending port range is required when client allocations are enabled."
                            ]}
                        )
                return attrs

        serializer = Input(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        put_setting("pterodactyl:guzzle:timeout", data["daemon_timeout"])
        put_setting("pterodactyl:guzzle:connect_timeout", data["daemon_connect_timeout"])
        put_setting(
            "pterodactyl:client_features:allocations:enabled",
            "true" if data["client_allocations_enabled"] else "false",
        )
        put_setting(
            "pterodactyl:client_features:allocations:range_start",
            data.get("client_allocations_range_start") or "",
        )
        put_setting(
            "pterodactyl:client_features:allocations:range_end",
            data.get("client_allocations_range_end") or "",
        )
        activity.log_request(request, "admin:settings.advanced")
        return Response(status=204)


class TestMailView(AdminApiMixin, APIView):
    def post(self, request):
        from django.core.mail import send_mail
        from django.conf import settings as django_settings

        send_mail(
            "Panel Test Message",
            "This is a test of the Panel mail system. You're good to go!",
            django_settings.DEFAULT_FROM_EMAIL,
            [request.user.email],
        )
        return Response(status=204)
