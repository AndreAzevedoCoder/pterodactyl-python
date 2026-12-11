"""Laravel interoperability: encryption payloads and bcrypt hashes."""

import base64
import hashlib
import hmac
import json

import pytest

from panel.core.laravel import (
    DecryptException,
    LaravelEncrypter,
    hash_password,
    verify_password,
)

KEY = "base64:" + base64.b64encode(b"0" * 32).decode()


def test_encrypt_decrypt_round_trip():
    enc = LaravelEncrypter(KEY)
    assert enc.decrypt(enc.encrypt("a-secret-token")) == "a-secret-token"


def test_encrypt_string_round_trip():
    enc = LaravelEncrypter(KEY)
    assert enc.decrypt_string(enc.encrypt_string("plain")) == "plain"


def test_payload_matches_laravel_structure():
    enc = LaravelEncrypter(KEY)
    payload = json.loads(base64.b64decode(enc.encrypt("value")))
    assert set(payload) == {"iv", "value", "mac", "tag"}
    assert len(base64.b64decode(payload["iv"])) == 16
    expected_mac = hmac.new(
        b"0" * 32, (payload["iv"] + payload["value"]).encode(), hashlib.sha256
    ).hexdigest()
    assert payload["mac"] == expected_mac


def test_decrypt_php_serialized_plaintext():
    """Laravel's encrypt() stores values PHP-serialized (s:N:"...";)."""
    enc = LaravelEncrypter(KEY)
    token = "x" * 64
    encrypted = enc.encrypt(token)  # serializes like Laravel's encrypt()
    assert enc.decrypt(encrypted) == token


def test_decrypt_rejects_tampered_mac():
    enc = LaravelEncrypter(KEY)
    payload = json.loads(base64.b64decode(enc.encrypt("value")))
    payload["mac"] = "0" * 64
    tampered = base64.b64encode(json.dumps(payload).encode()).decode()
    with pytest.raises(DecryptException):
        enc.decrypt(tampered)


def test_decrypt_rejects_wrong_key():
    enc = LaravelEncrypter(KEY)
    other = LaravelEncrypter("base64:" + base64.b64encode(b"1" * 32).decode())
    with pytest.raises(DecryptException):
        other.decrypt(enc.encrypt("value"))


def test_bcrypt_hash_uses_2y_prefix_and_verifies():
    hashed = hash_password("correct horse battery staple")
    assert hashed.startswith("$2y$")
    assert verify_password("correct horse battery staple", hashed)
    assert not verify_password("wrong", hashed)


def test_verify_accepts_2b_and_2a_prefixes():
    import bcrypt

    for prefix in (b"2a", b"2b"):
        raw = bcrypt.hashpw(b"secret", bcrypt.gensalt(4, prefix=prefix)).decode()
        assert verify_password("secret", raw)


def test_verify_handles_garbage():
    assert not verify_password("x", "")
    assert not verify_password("x", "not-a-hash")
