"""
JWTs the panel issues for direct browser → Wings access, ported from
app/Services/Nodes/NodeJwt.php.

Signed HS256 with the node's decrypted daemon_token. Wings requires integer
unix-second date claims; ``aud`` is an array; ``jti`` (and ``sub`` for
transfers) are duplicated into the JOSE header.
"""

import hashlib
import secrets
import string
import time
from urllib.parse import unquote

import jwt as pyjwt
from django.conf import settings

from panel.core.laravel import encrypter

SCOPE_WEBSOCKET = "websocket"
SCOPE_FILE_UPLOAD = "file-upload"
SCOPE_FILE_DOWNLOAD = "file-download"
SCOPE_BACKUP_DOWNLOAD = "backup-download"
SCOPE_TRANSFER = "transfer"

_ALNUM = string.ascii_letters + string.digits


def _random_id(length: int = 16) -> str:
    return "".join(secrets.choice(_ALNUM) for _ in range(length))


def issue(
    node,
    *,
    scope: str,
    identified_by: str,
    ttl_seconds: int,
    claims: dict | None = None,
    user=None,
    subject: str | None = None,
) -> str:
    now = int(time.time())
    jti = hashlib.sha256(identified_by.encode()).hexdigest()

    payload = {
        "iss": settings.APP_URL,
        "aud": [node.connection_address],
        "jti": jti,
        "iat": now,
        "nbf": now - 300,
        "exp": now + ttl_seconds,
    }
    if subject:
        payload["sub"] = subject
    payload.update(claims or {})
    payload["scope"] = scope
    if user is not None:
        payload["user_uuid"] = user.uuid
    payload["unique_id"] = _random_id()

    headers = {"jti": jti}
    if subject:
        headers["sub"] = subject

    key = encrypter().decrypt(node.daemon_token)
    return pyjwt.encode(payload, key, algorithm="HS256", headers=headers)


def websocket_token(node, server, user, permissions: list[str]) -> str:
    return issue(
        node,
        scope=SCOPE_WEBSOCKET,
        identified_by=f"{user.id}{server.uuid}",
        ttl_seconds=600,
        claims={"server_uuid": server.uuid, "permissions": permissions},
        user=user,
    )


def file_upload_token(server, user) -> str:
    return issue(
        server.node,
        scope=SCOPE_FILE_UPLOAD,
        identified_by=f"{user.id}{server.uuid}",
        ttl_seconds=900,
        claims={"server_uuid": server.uuid},
        user=user,
    )


def file_download_token(server, user, file_path: str) -> str:
    return issue(
        server.node,
        scope=SCOPE_FILE_DOWNLOAD,
        identified_by=f"{user.id}{server.uuid}",
        ttl_seconds=900,
        claims={"file_path": unquote(file_path), "server_uuid": server.uuid},
        user=user,
    )


def backup_download_token(server, user, backup) -> str:
    return issue(
        server.node,
        scope=SCOPE_BACKUP_DOWNLOAD,
        identified_by=f"{user.id}{server.uuid}",
        ttl_seconds=900,
        claims={"backup_uuid": backup.uuid, "server_uuid": server.uuid},
        user=user,
    )
