"""
Session authentication endpoints, ported from the /auth routes: login with
optional 2FA checkpoint, and logout.

A login against a 2FA-enabled account answers ``complete: false`` plus a
short-lived confirmation token; the checkpoint endpoint exchanges that token
plus a TOTP code or recovery token for the session.
"""

import secrets

from django.contrib.auth import login as django_login
from django.contrib.auth import logout as django_logout
from django.core.cache import cache
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from panel.api.authentication import CsrfExemptSessionAuthentication
from panel.api.exceptions import DisplayException
from panel.core import activity
from panel.core.models import User
from panel.services import two_factor

CHECKPOINT_TTL = 300  # seconds


class LoginThrottle(AnonRateThrottle):
    rate = "10/minute"


class LoginView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = []
    throttle_classes = [LoginThrottle]

    def post(self, request):
        identity = request.data.get("user") or request.data.get("username")
        password = request.data.get("password")
        if not identity or not password:
            raise DisplayException("These credentials do not match our records.")

        field = "email" if "@" in identity else "username"
        user = User.objects.filter(**{field: identity.lower()}).first()
        if user is None or not user.check_password(password):
            activity.log(
                "auth:fail",
                ip=request.META.get("REMOTE_ADDR", ""),
                properties={"identifier": identity, "using_totp": False},
            )
            raise DisplayException("These credentials do not match our records.")

        if user.use_totp:
            token = secrets.token_urlsafe(40)
            cache.set(f"login-checkpoint:{token}", user.id, CHECKPOINT_TTL)
            return Response({"complete": False, "confirmation_token": token})

        django_login(request, user, backend="panel.core.auth_backends.EmailOrUsernameBackend")
        activity.log_request(request, "auth:success", subjects=[user])
        return Response({"complete": True})


class LoginCheckpointView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = []
    throttle_classes = [LoginThrottle]

    EXPIRED = (
        "The authentication token provided has expired, please refresh the page "
        "and try again."
    )

    def post(self, request):
        token = request.data.get("confirmation_token")
        user_id = cache.get(f"login-checkpoint:{token}") if token else None
        if user_id is None:
            raise DisplayException(self.EXPIRED)

        user = User.objects.filter(id=user_id).first()
        if user is None:
            raise DisplayException(self.EXPIRED)

        code = request.data.get("authentication_code")
        recovery = request.data.get("recovery_token")

        if recovery:
            if not two_factor.consume_recovery_token(user, str(recovery)):
                raise DisplayException("The recovery token provided is not valid.")
        elif code:
            if not two_factor.verify_login_code(user, str(code)):
                raise DisplayException("The provided authentication token is invalid.")
        else:
            raise DisplayException("The provided authentication token is invalid.")

        cache.delete(f"login-checkpoint:{token}")
        django_login(request, user, backend="panel.core.auth_backends.EmailOrUsernameBackend")
        activity.log_request(request, "auth:success", subjects=[user])
        return Response({"complete": True})


class LogoutView(APIView):
    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = []

    def post(self, request):
        django_logout(request)
        return Response(status=204)


class RequestPasswordResetView(APIView):
    """POST /auth/password — email a reset link.

    Always answers 200 with the same message so the endpoint cannot be used to
    probe which email addresses exist.
    """

    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = []
    throttle_classes = [LoginThrottle]

    MESSAGE = "If an account using that email exists, a password reset link was sent."

    def post(self, request):
        from django.contrib.auth.tokens import default_token_generator

        from panel.services import mail

        email = str(request.data.get("email", "")).lower()
        user = User.objects.filter(email=email).first()
        if user is not None:
            mail.send_password_reset(user, default_token_generator.make_token(user))
        return Response({"status": self.MESSAGE})


class ResetPasswordView(APIView):
    """POST /auth/password/reset — exchange a reset token for a new password."""

    authentication_classes = [CsrfExemptSessionAuthentication]
    permission_classes = []
    throttle_classes = [LoginThrottle]

    def post(self, request):
        from django.contrib.auth.password_validation import validate_password
        from django.contrib.auth.tokens import default_token_generator
        from django.core.exceptions import ValidationError as DjangoValidationError
        from rest_framework.exceptions import ValidationError

        email = str(request.data.get("email", "")).lower()
        token = str(request.data.get("token", ""))
        password = request.data.get("password")
        confirmation = request.data.get("password_confirmation")

        if not password or password != confirmation:
            raise ValidationError(
                {"password": ["The password confirmation does not match."]}
            )

        user = User.objects.filter(email=email).first()
        if user is None or not default_token_generator.check_token(user, token):
            raise DisplayException("This password reset token is invalid.")

        try:
            validate_password(password, user=user)
        except DjangoValidationError as exc:
            raise ValidationError({"password": exc.messages})

        user.set_password(password)
        user.save(update_fields=["password", "updated_at"])
        activity.log_request(request, "auth:reset-password", subjects=[user])
        return Response(status=204)
