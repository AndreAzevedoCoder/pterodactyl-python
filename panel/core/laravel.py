"""
Interoperability with secrets written by the Laravel panel.

Two pieces matter for a drop-in takeover of an existing database:

* ``LaravelEncrypter`` reads/writes the AES-256-CBC payloads produced by
  Laravel's ``Crypt`` facade (api_keys.token, nodes.daemon_token,
  databases.password, database_hosts.password, users.totp_secret).
* ``LaravelBcryptPasswordHasher`` verifies the ``$2y$`` bcrypt hashes Laravel
  stores in users.password, and writes compatible hashes so a rollback to the
  PHP panel keeps working.
"""

import base64
import hashlib
import hmac
import json
import os

import bcrypt as bcrypt_lib
import phpserialize
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.conf import settings


class DecryptException(Exception):
    pass


class LaravelEncrypter:
    """AES-256-CBC encrypter compatible with Laravel's Crypt facade."""

    def __init__(self, key: str | bytes | None = None):
        key = key if key is not None else settings.APP_KEY
        if isinstance(key, str):
            if key.startswith("base64:"):
                key = base64.b64decode(key[len("base64:"):])
            else:
                key = key.encode()
        if len(key) != 32:
            raise ValueError("APP_KEY must decode to 32 bytes for AES-256-CBC.")
        self.key = key

    def encrypt(self, value: str, serialize: bool = True) -> str:
        """Encrypt ``value`` the way Laravel's encrypt() helper does.

        With ``serialize=True`` the plaintext is PHP-serialized first, which is
        what the PHP panel's plain encrypt()/decrypt() calls expect.
        """
        plaintext = (
            phpserialize.dumps(value) if serialize else value.encode()
        )

        iv = os.urandom(16)
        padder = padding.PKCS7(128).padder()
        padded = padder.update(plaintext) + padder.finalize()
        cipher = Cipher(algorithms.AES(self.key), modes.CBC(iv))
        encryptor = cipher.encryptor()
        ciphertext = encryptor.update(padded) + encryptor.finalize()

        iv_b64 = base64.b64encode(iv).decode()
        value_b64 = base64.b64encode(ciphertext).decode()
        mac = hmac.new(
            self.key, (iv_b64 + value_b64).encode(), hashlib.sha256
        ).hexdigest()

        payload = json.dumps(
            {"iv": iv_b64, "value": value_b64, "mac": mac, "tag": ""},
            separators=(",", ":"),
        )
        return base64.b64encode(payload.encode()).decode()

    def encrypt_string(self, value: str) -> str:
        return self.encrypt(value, serialize=False)

    def decrypt(self, payload: str, unserialize: bool = True) -> str:
        try:
            data = json.loads(base64.b64decode(payload))
            iv_b64, value_b64 = data["iv"], data["value"]

            expected_mac = hmac.new(
                self.key, (iv_b64 + value_b64).encode(), hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(expected_mac, data["mac"]):
                raise DecryptException("MAC verification failed.")

            iv = base64.b64decode(iv_b64)
            ciphertext = base64.b64decode(value_b64)
            cipher = Cipher(algorithms.AES(self.key), modes.CBC(iv))
            decryptor = cipher.decryptor()
            padded = decryptor.update(ciphertext) + decryptor.finalize()
            unpadder = padding.PKCS7(128).unpadder()
            plaintext = unpadder.update(padded) + unpadder.finalize()
        except DecryptException:
            raise
        except Exception as exc:
            raise DecryptException(f"Could not decrypt payload: {exc}") from exc

        if unserialize and plaintext[:2] == b"s:" and plaintext.endswith(b';'):
            return phpserialize.loads(plaintext).decode()
        return plaintext.decode()

    def decrypt_string(self, payload: str) -> str:
        return self.decrypt(payload, unserialize=False)


_default_encrypter: LaravelEncrypter | None = None


def encrypter() -> LaravelEncrypter:
    global _default_encrypter
    if _default_encrypter is None:
        _default_encrypter = LaravelEncrypter()
    return _default_encrypter


def hash_password(raw_password: str) -> str:
    """Hash a password as a bare ``$2y$`` bcrypt string, like Laravel does.

    The legacy users table stores bcrypt hashes with no Django algorithm
    prefix, so the User model bypasses Django's hasher registry and calls
    these helpers directly.
    """
    hashed = bcrypt_lib.hashpw(raw_password.encode(), bcrypt_lib.gensalt(12)).decode()
    if hashed.startswith(("$2b$", "$2a$")):
        hashed = "$2y$" + hashed[4:]
    return hashed


def verify_password(raw_password: str, encoded: str) -> bool:
    if not encoded:
        return False
    candidate = encoded
    if candidate.startswith("$2y$"):
        candidate = "$2b$" + candidate[4:]
    try:
        return bcrypt_lib.checkpw(raw_password.encode(), candidate.encode())
    except ValueError:
        return False
