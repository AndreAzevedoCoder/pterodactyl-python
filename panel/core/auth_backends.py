from django.contrib.auth.backends import BaseBackend

from panel.core.models import User


class EmailOrUsernameBackend(BaseBackend):
    """Authenticate with either the username or the email address."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None or password is None:
            return None

        field = "email" if "@" in username else "username"
        user = User.objects.filter(**{field: username.lower()}).first()
        if user is not None and user.check_password(password):
            return user
        return None

    def get_user(self, user_id):
        return User.objects.filter(pk=user_id).first()
