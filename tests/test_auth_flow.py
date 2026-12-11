"""Session login flow, including the 2FA checkpoint."""

import pyotp
import pytest

from panel.core.laravel import encrypter
from panel.services import two_factor

pytestmark = pytest.mark.django_db


def test_login_with_username(api, user):
    response = api.post(
        "/auth/login", {"user": "alice", "password": "password123"}, format="json"
    )
    assert response.status_code == 200
    assert response.json()["complete"] is True
    # Session is live: the account endpoint now answers.
    assert api.get("/api/client/account").status_code == 200


def test_login_with_email(api, user):
    response = api.post(
        "/auth/login",
        {"user": "alice@example.com", "password": "password123"},
        format="json",
    )
    assert response.json()["complete"] is True


def test_login_wrong_password(api, user):
    response = api.post(
        "/auth/login", {"user": "alice", "password": "nope"}, format="json"
    )
    assert response.status_code == 400
    assert "credentials" in response.json()["detail"]


def test_login_with_two_factor_checkpoint(api, user):
    secret = two_factor.setup(user)["secret"]
    two_factor.toggle(user, pyotp.TOTP(secret).now(), state=True)

    response = api.post(
        "/auth/login", {"user": "alice", "password": "password123"}, format="json"
    )
    data = response.json()
    assert data["complete"] is False
    token = data["confirmation_token"]

    # Wrong code is rejected.
    bad = api.post(
        "/auth/login/checkpoint",
        {"confirmation_token": token, "authentication_code": "000000"},
        format="json",
    )
    assert bad.status_code == 400

    good = api.post(
        "/auth/login/checkpoint",
        {"confirmation_token": token, "authentication_code": pyotp.TOTP(secret).now()},
        format="json",
    )
    assert good.status_code == 200
    assert good.json()["complete"] is True


def test_login_with_recovery_token(api, user):
    secret = two_factor.setup(user)["secret"]
    tokens = two_factor.toggle(user, pyotp.TOTP(secret).now(), state=True)

    token = api.post(
        "/auth/login", {"user": "alice", "password": "password123"}, format="json"
    ).json()["confirmation_token"]

    response = api.post(
        "/auth/login/checkpoint",
        {"confirmation_token": token, "recovery_token": tokens[0]},
        format="json",
    )
    assert response.status_code == 200
    # The consumed token no longer works.
    assert user.recovery_tokens.count() == 9


def test_totp_replay_protection(user):
    secret = two_factor.setup(user)["secret"]
    code = pyotp.TOTP(secret).now()
    assert two_factor.verify_login_code(user, code) is True
    assert two_factor.verify_login_code(user, code) is False


def test_logout(api, user):
    api.post("/auth/login", {"user": "alice", "password": "password123"}, format="json")
    assert api.post("/auth/logout").status_code == 204
    assert api.get("/api/client/account").status_code == 401


def test_totp_secret_stored_encrypted(user):
    secret = two_factor.setup(user)["secret"]
    user.refresh_from_db()
    assert user.totp_secret != secret
    assert encrypter().decrypt(user.totp_secret) == secret
