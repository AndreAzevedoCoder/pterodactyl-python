"""
HTTP client for the Wings daemon, ported from app/Services/Daemon/*.

Outbound requests authenticate with ``Authorization: Bearer <decrypted
daemon_token>`` (the bare token — the ``<token_id>.<token>`` pair is only used
for inbound Wings → panel requests).
"""

import os

import requests

from panel.core.laravel import encrypter


class DaemonConnectionError(Exception):
    """A request to the daemon failed.

    ``status_code`` mirrors the PHP panel's mapping: 504 when the daemon was
    unreachable, otherwise the upstream status is passed through.
    """

    def __init__(self, message: str, status_code: int = 504):
        super().__init__(message)
        self.status_code = status_code


DEFAULT_TIMEOUT = float(os.environ.get("GUZZLE_TIMEOUT", 15))
CONNECT_TIMEOUT = float(os.environ.get("GUZZLE_CONNECT_TIMEOUT", 5))
ARCHIVE_TIMEOUT = 900.0


class DaemonConnection:
    def __init__(self, base_url: str, token: str, verify: bool = True):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            }
        )
        self.verify = verify

    @classmethod
    def for_node(cls, node) -> "DaemonConnection":
        token = encrypter().decrypt(node.daemon_token)
        return cls(node.connection_address, token)

    def request(
        self,
        method: str,
        path: str,
        *,
        json=None,
        params=None,
        data=None,
        timeout: float | None = None,
        use_status_code: bool = True,
    ):
        url = self.base_url + path
        try:
            response = self.session.request(
                method,
                url,
                json=json,
                params=params,
                data=data,
                timeout=(CONNECT_TIMEOUT, timeout or DEFAULT_TIMEOUT),
                verify=self.verify,
            )
        except requests.RequestException as exc:
            raise DaemonConnectionError(
                f"Could not establish a connection to the daemon: {exc}", 504
            ) from exc

        if response.status_code >= 400:
            detail = ""
            if response.status_code < 500:
                try:
                    detail = response.json().get("error", "")
                except ValueError:
                    detail = ""
            status = response.status_code if use_status_code else 504
            raise DaemonConnectionError(
                detail or f"Daemon returned HTTP {response.status_code}.", status
            )
        return response


class NodeClient:
    """Node-scoped daemon endpoints."""

    def __init__(self, node):
        self.node = node
        self.connection = DaemonConnection.for_node(node)

    def system_information(self) -> dict:
        return self.connection.request("GET", "/api/system").json()

    def update_configuration(self, configuration: dict):
        self.connection.request("POST", "/api/update", json=configuration)


class ServerClient:
    """Server-scoped daemon endpoints (power, commands, details, logs)."""

    def __init__(self, server):
        self.server = server
        self.connection = DaemonConnection.for_node(server.node)
        self.prefix = f"/api/servers/{server.uuid}"

    def details(self) -> dict:
        response = self.connection.request(
            "GET", self.prefix, use_status_code=False
        )
        return response.json()

    def create(self, start_on_completion: bool = False):
        self.connection.request(
            "POST",
            "/api/servers",
            json={"uuid": self.server.uuid, "start_on_completion": start_on_completion},
        )

    def sync(self):
        self.connection.request("POST", f"{self.prefix}/sync")

    def delete(self):
        self.connection.request("DELETE", self.prefix)

    def reinstall(self):
        self.connection.request("POST", f"{self.prefix}/reinstall")

    def power(self, action: str):
        self.connection.request("POST", f"{self.prefix}/power", json={"action": action})

    def send_commands(self, commands: list[str]):
        self.connection.request(
            "POST", f"{self.prefix}/commands", json={"commands": commands}
        )

    def logs(self, lines: int = 100) -> list[str]:
        response = self.connection.request(
            "GET", f"{self.prefix}/logs", params={"size": lines}
        )
        return response.json().get("data") or []


class FilesClient:
    """File manager endpoints, all under /api/servers/{uuid}/files/."""

    def __init__(self, server):
        self.server = server
        self.connection = DaemonConnection.for_node(server.node)
        self.prefix = f"/api/servers/{server.uuid}/files"

    def contents(self, path: str) -> bytes:
        response = self.connection.request(
            "GET", f"{self.prefix}/contents", params={"file": path}
        )
        return response.content

    def write(self, path: str, content: bytes | str):
        self.connection.request(
            "POST", f"{self.prefix}/write", params={"file": path}, data=content
        )

    def list_directory(self, directory: str) -> list[dict]:
        response = self.connection.request(
            "GET", f"{self.prefix}/list-directory", params={"directory": directory}
        )
        return response.json()

    def create_directory(self, name: str, path: str):
        self.connection.request(
            "POST", f"{self.prefix}/create-directory", json={"name": name, "path": path}
        )

    def rename(self, root: str, files: list[dict]):
        self.connection.request(
            "PUT", f"{self.prefix}/rename", json={"root": root or "/", "files": files}
        )

    def copy(self, location: str):
        self.connection.request("POST", f"{self.prefix}/copy", json={"location": location})

    def delete(self, root: str, files: list[str]):
        self.connection.request(
            "POST", f"{self.prefix}/delete", json={"root": root, "files": files}
        )

    def compress(self, root: str, files: list[str]) -> dict:
        response = self.connection.request(
            "POST",
            f"{self.prefix}/compress",
            json={"root": root, "files": files},
            timeout=ARCHIVE_TIMEOUT,
        )
        return response.json()

    def decompress(self, root: str, file: str):
        self.connection.request(
            "POST",
            f"{self.prefix}/decompress",
            json={"root": root, "file": file},
            timeout=ARCHIVE_TIMEOUT,
        )

    def chmod(self, root: str, files: list[dict]):
        self.connection.request(
            "POST", f"{self.prefix}/chmod", json={"root": root, "files": files}
        )

    def pull(self, url: str, root: str, file_name: str | None = None,
             use_header: bool | None = None, foreground: bool | None = None):
        payload = {"url": url, "root": root}
        if file_name is not None:
            payload["file_name"] = file_name
        if use_header is not None:
            payload["use_header"] = use_header
        if foreground is not None:
            payload["foreground"] = foreground
        self.connection.request("POST", f"{self.prefix}/pull", json=payload)


class BackupsClient:
    def __init__(self, server):
        self.server = server
        self.connection = DaemonConnection.for_node(server.node)
        self.prefix = f"/api/servers/{server.uuid}/backup"

    def create(self, backup, adapter: str):
        self.connection.request(
            "POST",
            self.prefix,
            json={
                "adapter": adapter,
                "uuid": backup.uuid,
                "ignore": "\n".join(backup.ignored_files or []),
            },
        )

    def restore(self, backup, adapter: str, truncate: bool, download_url: str = ""):
        self.connection.request(
            "POST",
            f"{self.prefix}/{backup.uuid}/restore",
            json={
                "adapter": adapter,
                "truncate_directory": truncate,
                "download_url": download_url,
            },
        )

    def delete(self, backup):
        self.connection.request("DELETE", f"{self.prefix}/{backup.uuid}")
