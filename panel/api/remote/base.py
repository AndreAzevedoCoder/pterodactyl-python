"""
Base plumbing for /api/remote views.

Wings parses error bodies in the Laravel ``{"errors": [{code, status,
detail}]}`` envelope, so this surface keeps that error format (unlike the
human-facing APIs, which use standard DRF errors).
"""

from django.db.models import Q
from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import APIView

from panel.api.remote.authentication import IsNode, NodeAuthentication
from panel.core.models import Server


class RemoteForbidden(exceptions.APIException):
    status_code = 403
    default_detail = "Requesting node does not have permission to access this server."
    default_code = "HttpForbiddenException"


class RemoteConflict(exceptions.APIException):
    status_code = 409
    default_code = "ConflictHttpException"


class RemoteBadRequest(exceptions.APIException):
    status_code = 400
    default_code = "BadRequestHttpException"


class RemoteApiView(APIView):
    authentication_classes = [NodeAuthentication]
    permission_classes = [IsNode]
    throttle_classes = []  # the daemon group is not rate limited

    def handle_exception(self, exc):
        response = super().handle_exception(exc)
        if isinstance(exc, exceptions.ValidationError):
            response.status_code = 422  # Laravel-style, what Wings expects
        response.data = {"errors": self._errors(exc, response)}
        return response

    def _errors(self, exc, response) -> list[dict]:
        status = str(response.status_code)
        if isinstance(exc, exceptions.ValidationError):
            errors = []
            for field, messages in self._flatten(exc.detail):
                for message in messages:
                    errors.append(
                        {
                            "code": "ValidationException",
                            "status": status,
                            "detail": str(message),
                            "meta": {
                                "source_field": field,
                                "rule": getattr(message, "code", "") or "",
                            },
                        }
                    )
            return errors

        code_map = {
            exceptions.NotAuthenticated: "HttpException",
            exceptions.AuthenticationFailed: "HttpException",
            exceptions.PermissionDenied: "AccessDeniedHttpException",
            exceptions.NotFound: "ModelNotFoundException",
        }
        code = getattr(exc, "default_code", None)
        for klass, mapped in code_map.items():
            if isinstance(exc, klass):
                code = mapped
        if isinstance(exc, exceptions.NotFound):
            detail = "The requested resource could not be found on the server."
        else:
            detail = str(getattr(exc, "detail", "")) or "An unexpected error was encountered."
        return [{"code": code or exc.__class__.__name__, "status": status, "detail": detail}]

    @staticmethod
    def _flatten(detail, prefix=""):
        if isinstance(detail, dict):
            for key, value in detail.items():
                dotted = f"{prefix}.{key}" if prefix else str(key)
                yield from RemoteApiView._flatten(value, dotted)
        elif isinstance(detail, list) and detail and isinstance(detail[0], (dict, list)):
            for index, value in enumerate(detail):
                yield from RemoteApiView._flatten(value, f"{prefix}.{index}")
        else:
            messages = detail if isinstance(detail, list) else [detail]
            yield prefix or "non_field_errors", messages

    # -- helpers --------------------------------------------------------------

    @property
    def node(self):
        return self.request.auth

    def get_server(self, uuid: str, *, allow_transfer_nodes: bool = False) -> Server:
        server = (
            Server.objects.select_related("node", "egg", "allocation")
            .filter(Q(uuid=uuid) | Q(uuid_short=uuid))
            .first()
        )
        if server is None:
            raise exceptions.NotFound()

        if server.node_id == self.node.id:
            return server

        if allow_transfer_nodes:
            transfer = server.active_transfer
            if transfer is not None and self.node.id in (
                transfer.old_node, transfer.new_node
            ):
                return server

        raise RemoteForbidden()


def no_content() -> Response:
    return Response(status=204)
