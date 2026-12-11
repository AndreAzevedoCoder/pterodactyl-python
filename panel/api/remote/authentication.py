"""
Node (Wings → panel) authentication for /api/remote.

Wings authenticates with ``Authorization: Bearer <daemon_token_id>.<daemon_token>``
— exactly two non-empty dot-separated parts. The token id looks the node up;
the plaintext token is compared in constant time against the stored
(Laravel-encrypted) value.
"""

import hmac

from rest_framework import authentication, exceptions
from rest_framework.permissions import BasePermission

from panel.core.laravel import DecryptException, encrypter
from panel.core.models import Node


class NodePrincipal:
    """Stand-in request.user for an authenticated Wings daemon."""

    is_authenticated = True
    is_active = True

    def __init__(self, node: Node):
        self.node = node

    def __str__(self):
        return f"node:{self.node.daemon_token_id}"


class BadTokenFormat(exceptions.APIException):
    status_code = 400
    default_detail = "The Authorization header provided was not in a valid format."
    default_code = "bad_authorization_header"


class NodeAuthentication(authentication.BaseAuthentication):
    keyword = "Bearer"

    def authenticate(self, request):
        header = authentication.get_authorization_header(request).decode()
        if not header or not header.startswith(f"{self.keyword} "):
            raise exceptions.NotAuthenticated()

        token = header[len(self.keyword) + 1 :].strip()
        parts = token.split(".")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise BadTokenFormat()

        node = Node.objects.filter(daemon_token_id=parts[0]).first()
        if node is not None:
            try:
                stored = encrypter().decrypt(node.daemon_token)
            except DecryptException:
                stored = None
            if stored is not None and hmac.compare_digest(stored, parts[1]):
                return (NodePrincipal(node), node)

        raise exceptions.PermissionDenied("You are not authorized to access this resource.")

    def authenticate_header(self, request):
        return self.keyword


class IsNode(BasePermission):
    def has_permission(self, request, view):
        return isinstance(request.auth, Node)
