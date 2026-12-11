"""Client API: account, API keys, SSH keys, and 2FA endpoints."""

import pyotp
import pytest

from panel.core.laravel import encrypter
from panel.core.models import ApiKey

pytestmark = pytest.mark.django_db


def test_account_requires_authentication(api):
    response = api.get("/api/client/account")
    assert response.status_code == 403 or response.status_code == 401


def test_account_details(api, user):
    api.force_authenticate(user)
    data = api.get("/api/client/account").json()
    assert data["username"] == "alice"
    assert data["email"] == "alice@example.com"
    assert data["admin"] is False


def test_account_name_update(api, user):
    api.force_authenticate(user)
    response = api.patch(
        "/api/client/account", {"first_name": "Alice", "last_name": "Doe"}, format="json"
    )
    assert response.status_code == 200
    user.refresh_from_db()
    assert user.name == "Alice Doe"


def test_update_email_wrong_password_rejected_before_uniqueness(api, user):
    api.force_authenticate(user)
    response = api.put(
        "/api/client/account/email",
        {"email": "taken@example.com", "password": "wrong"},
        format="json",
    )
    assert response.status_code == 400
    assert "password" in response.json()["detail"].lower()


def test_update_email(api, user):
    api.force_authenticate(user)
    response = api.put(
        "/api/client/account/email",
        {"email": "New@Example.com", "password": "password123"},
        format="json",
    )
    assert response.status_code == 204
    user.refresh_from_db()
    assert user.email == "new@example.com"  # normalized lowercase


def test_update_password_validates_confirmation(api, user):
    api.force_authenticate(user)
    response = api.put(
        "/api/client/account/password",
        {
            "current_password": "password123",
            "password": "newpassword99",
            "password_confirmation": "different",
        },
        format="json",
    )
    assert response.status_code == 400
    assert "password_confirmation" in response.json()


def test_update_password_enforces_django_validators(api, user):
    api.force_authenticate(user)
    response = api.put(
        "/api/client/account/password",
        {
            "current_password": "password123",
            "password": "short",
            "password_confirmation": "short",
        },
        format="json",
    )
    assert response.status_code == 400
    assert "password" in response.json()


def test_update_password(api, user):
    api.force_authenticate(user)
    response = api.put(
        "/api/client/account/password",
        {
            "current_password": "password123",
            "password": "newpassword99",
            "password_confirmation": "newpassword99",
        },
        format="json",
    )
    assert response.status_code == 204
    user.refresh_from_db()
    assert user.check_password("newpassword99")


def test_api_key_lifecycle(api, user):
    api.force_authenticate(user)

    created = api.post(
        "/api/client/account/api-keys",
        {"description": "test key"},
        format="json",
    )
    assert created.status_code == 201
    body = created.json()
    secret_token = body["secret_token"]
    assert secret_token.startswith("ptlc_")
    assert len(secret_token) == 48

    listed = api.get("/api/client/account/api-keys").json()
    assert isinstance(listed, list)
    assert len(listed) == 1
    assert "secret_token" not in listed[0]  # plaintext shown exactly once

    identifier = body["identifier"]
    assert api.delete(f"/api/client/account/api-keys/{identifier}").status_code == 204
    assert user.api_keys.count() == 0


def test_api_key_bearer_authentication(api, user):
    api.force_authenticate(user)
    secret_token = api.post(
        "/api/client/account/api-keys",
        {"description": "bearer test"},
        format="json",
    ).json()["secret_token"]
    api.force_authenticate(None)

    api.credentials(HTTP_AUTHORIZATION=f"Bearer {secret_token}")
    response = api.get("/api/client/account")
    assert response.status_code == 200
    assert response.json()["username"] == "alice"

    key = ApiKey.objects.get(identifier=secret_token[:16])
    assert key.last_used_at is not None

    api.credentials(HTTP_AUTHORIZATION="Bearer " + "ptlc_" + "x" * 43)
    assert api.get("/api/client/account").status_code == 401


def test_application_key_rejected_on_client_api(api, user):
    secret = "s" * 32
    key = ApiKey.objects.create(
        user=user,
        key_type=ApiKey.TYPE_APPLICATION,
        identifier=ApiKey.generate_identifier(ApiKey.TYPE_APPLICATION),
        token=encrypter().encrypt(secret),
    )
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {key.identifier}{secret}")
    assert api.get("/api/client/account").status_code == 403


def test_two_factor_full_flow(api, user):
    api.force_authenticate(user)

    setup = api.get("/api/client/account/two-factor")
    assert setup.status_code == 200
    secret = setup.json()["secret"]
    assert len(secret) == 32
    assert setup.json()["image_url_data"].startswith("otpauth://totp/")

    code = pyotp.TOTP(secret).now()
    enabled = api.post(
        "/api/client/account/two-factor",
        {"code": code, "password": "password123"},
        format="json",
    )
    assert enabled.status_code == 200
    assert len(enabled.json()["recovery_tokens"]) == 10

    user.refresh_from_db()
    assert user.use_totp is True
    assert user.recovery_tokens.count() == 10

    disabled = api.post(
        "/api/client/account/two-factor/disable",
        {"password": "password123"},
        format="json",
    )
    assert disabled.status_code == 204
    user.refresh_from_db()
    assert user.use_totp is False
    assert user.totp_secret is None


def test_two_factor_rejects_bad_code(api, user):
    api.force_authenticate(user)
    api.get("/api/client/account/two-factor")
    response = api.post(
        "/api/client/account/two-factor",
        {"code": "000000", "password": "password123"},
        format="json",
    )
    assert response.status_code == 400


def test_ssh_key_lifecycle(api, user):
    api.force_authenticate(user)
    public_key = (
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB5ycDl8vyVXM1HDFkiQ0n0YDJjQ8nAGukUcZD2Il3Z7 test@host"
    )
    created = api.post(
        "/api/client/account/ssh-keys",
        {"name": "laptop", "public_key": public_key},
        format="json",
    )
    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "laptop"
    assert body["fingerprint"].startswith("SHA256:")

    # Duplicate keys are rejected.
    duplicate = api.post(
        "/api/client/account/ssh-keys",
        {"name": "again", "public_key": public_key},
        format="json",
    )
    assert duplicate.status_code == 400

    listed = api.get("/api/client/account/ssh-keys").json()
    assert len(listed) == 1

    assert api.delete(f"/api/client/account/ssh-keys/{body['id']}").status_code == 204
    assert api.get("/api/client/account/ssh-keys").json() == []
    # Soft-deleted, not gone.
    assert user.ssh_keys.count() == 1


def test_account_activity(api, user):
    api.force_authenticate(user)
    api.put(
        "/api/client/account/email",
        {"email": "activity@example.com", "password": "password123"},
        format="json",
    )
    body = api.get("/api/client/account/activity").json()
    assert body["count"] == 1
    entry = body["results"][0]
    assert entry["event"] == "user:account.email-changed"
    assert entry["actor"]["username"] == "alice"
    assert entry["is_api"] is False

    filters = api.get("/api/client/account/activity/filters").json()
    assert filters["events"] == ["user:account.email-changed"]
    assert filters["users"][0]["username"] == "alice"
