"""Translate Wings connection failures into API exceptions."""

from panel.api.exceptions import DaemonConnectionApiException
from panel.services.wings import DaemonConnectionError


def daemon_call(call):
    try:
        return call()
    except DaemonConnectionError as exc:
        status = exc.status_code if exc.status_code >= 500 else 502
        raise DaemonConnectionApiException(status_code=status) from exc
