"""
Two-factor authentication actions, ported from app/Actions/Users/*.

The TOTP secret is a 32-character base32 string stored Laravel-encrypted in
users.totp_secret. Codes are standard SHA1/6-digit/30-second TOTP, verified
with a window of ±4 periods. Enabling 2FA issues ten 10-character recovery
tokens, stored bcrypt-hashed.
"""

import secrets
import string
import time
import urllib.parse

import pyotp
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from panel.core.laravel import encrypter, hash_password, verify_password
from panel.core.models import RecoveryToken, User

BASE32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
SECRET_LENGTH = 32
TOTP_WINDOW = int(getattr(settings, "TOTP_WINDOW", 4))
RECOVERY_TOKEN_COUNT = 10
RECOVERY_TOKEN_LENGTH = 10

_ALNUM = string.ascii_letters + string.digits


class TwoFactorTokenInvalid(Exception):
    pass


def setup(user: User, company: str = "Pterodactyl") -> dict:
    """Generate and store a new (encrypted) TOTP secret for the user.

    Returns the otpauth provisioning URI and the plaintext secret, matching
    GET /api/client/account/two-factor.
    """
    secret = "".join(secrets.choice(BASE32_ALPHABET) for _ in range(SECRET_LENGTH))
    user.totp_secret = encrypter().encrypt(secret)
    user.save(update_fields=["totp_secret", "updated_at"])

    company_enc = urllib.parse.quote("".join(company.split()), safe="")
    image_url_data = (
        f"otpauth://totp/{company_enc}:{urllib.parse.quote(user.email, safe='')}"
        f"?secret={secret}&issuer={company_enc}"
    )
    return {"image_url_data": image_url_data, "secret": secret}


def _verify_code(secret: str, code: str, window: int = TOTP_WINDOW) -> bool:
    totp = pyotp.TOTP(secret)
    return totp.verify(code, valid_window=window)


def toggle(user: User, code: str, state: bool | None = None) -> list[str]:
    """Verify ``code`` against the stored secret and enable/disable 2FA.

    When enabling, replaces all recovery tokens with ten fresh ones and
    returns their plaintext values (shown exactly once).
    """
    if not user.totp_secret:
        raise TwoFactorTokenInvalid("No two-factor secret is configured.")

    secret = encrypter().decrypt(user.totp_secret)
    if not _verify_code(secret, code):
        raise TwoFactorTokenInvalid("The provided authentication token is invalid.")

    enabling = state if state is not None else not user.use_totp
    tokens: list[str] = []

    with transaction.atomic():
        if enabling:
            user.recovery_tokens.all().delete()
            now = timezone.now()
            rows = []
            for _ in range(RECOVERY_TOKEN_COUNT):
                token = "".join(
                    secrets.choice(_ALNUM) for _ in range(RECOVERY_TOKEN_LENGTH)
                )
                tokens.append(token)
                rows.append(
                    RecoveryToken(user=user, token=hash_password(token), created_at=now)
                )
            RecoveryToken.objects.bulk_create(rows)

        user.totp_authenticated_at = None
        user.use_totp = enabling
        user.save(update_fields=["use_totp", "totp_authenticated_at", "updated_at"])

    return tokens


def disable(user: User):
    user.use_totp = False
    user.totp_secret = None
    user.totp_authenticated_at = None
    user.save(update_fields=["use_totp", "totp_secret", "totp_authenticated_at", "updated_at"])


def verify_login_code(user: User, code: str) -> bool:
    """Verify a login-time TOTP code with replay protection.

    A code from the same or an earlier 30-second window than the last
    successful authentication is rejected.
    """
    if not user.totp_secret:
        return False

    secret = encrypter().decrypt(user.totp_secret)
    if not _verify_code(secret, code):
        return False

    if user.totp_authenticated_at is not None:
        last_window = int(user.totp_authenticated_at.timestamp() // 30)
        current_window = int(time.time() // 30)
        if current_window <= last_window:
            return False

    user.totp_authenticated_at = timezone.now()
    user.save(update_fields=["totp_authenticated_at", "updated_at"])
    return True


def consume_recovery_token(user: User, token: str) -> bool:
    """Check ``token`` against the stored recovery tokens, deleting on match."""
    for row in user.recovery_tokens.all():
        if verify_password(token, row.token):
            row.delete()
            return True
    return False
