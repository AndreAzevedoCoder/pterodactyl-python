"""
Domain exceptions as plain DRF APIExceptions, rendered by DRF's standard
exception handler (``{"detail": ...}`` bodies, field-error dicts for
validation failures).
"""

from rest_framework import status
from rest_framework.exceptions import APIException


class DisplayException(APIException):
    """A user-facing business rule violation (limits reached, etc.)."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "The request could not be processed."
    default_code = "display_error"


class InvalidPasswordProvided(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "The password provided was invalid for this account."
    default_code = "invalid_password"


class DaemonConnectionApiException(APIException):
    status_code = status.HTTP_502_BAD_GATEWAY
    default_detail = (
        "There was an error while communicating with the machine running this server."
    )
    default_code = "daemon_connection"

    def __init__(self, detail=None, status_code=None):
        super().__init__(detail)
        if status_code is not None:
            self.status_code = status_code


class ServerStateConflict(APIException):
    """The server is in a state that blocks the requested action."""

    status_code = status.HTTP_409_CONFLICT
    default_code = "server_state_conflict"

    def __init__(self, server):
        if server.is_suspended():
            detail = "Server is currently suspended and the functionality requested is unavailable."
        elif server.node.is_under_maintenance():
            detail = "The node of this server is currently under maintenance and the functionality requested is unavailable."
        elif not server.is_installed():
            detail = "Server has not completed its installation process."
        elif server.status == server.STATUS_RESTORING_BACKUP:
            detail = "Server is currently restoring from a backup."
        else:
            detail = "Server is currently being transferred to a new machine."
        super().__init__(detail)
