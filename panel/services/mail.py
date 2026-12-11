"""Transactional mail: account setup, password resets, install notifications."""

import logging

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


def _send(subject: str, body: str, recipient: str):
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient])
    except Exception:
        logger.exception("Failed to send mail %r to %s", subject, recipient)


def send_password_reset(user, token: str):
    link = f"{settings.APP_URL.rstrip('/')}/auth/password/reset/{token}?email={user.email}"
    _send(
        "Reset Password",
        "You are receiving this email because we received a password reset "
        f"request for your account.\n\n{link}\n\n"
        "If you did not request a password reset, no further action is required.",
        user.email,
    )


def send_account_created(user, token: str | None = None):
    body = (
        f"A new account has been created for you on {settings.APP_URL}.\n\n"
        f"Username: {user.username}\nEmail: {user.email}\n"
    )
    if token:
        body += (
            "\nSet up your account password here:\n"
            f"{settings.APP_URL.rstrip('/')}/auth/password/reset/{token}?email={user.email}\n"
        )
    _send("Account Created", body, user.email)


def send_server_installed(server):
    if not settings.SEND_INSTALL_NOTIFICATION:
        return
    _send(
        "Server Installed",
        f"Your server \"{server.name}\" has finished installing and is now "
        f"ready for you to use.\n\n{settings.APP_URL}",
        server.owner.email,
    )
