"""
/api/admin/nodes extras beyond the application API: daemon system-information
proxy, utilization, the auto-deploy token, the config.yml blob (session-only),
tag syncing, and bulk allocation management.
"""

import secrets
import string

from django.conf import settings
from django.db.models import Sum
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from panel.api.admin.mixins import AdminApiMixin, RequiresSession
from panel.api.admin.tags import sync_tags
from panel.api.exceptions import DaemonConnectionApiException
from panel.core import activity
from panel.core.laravel import encrypter
from panel.core.models import ApiKey, Node
from panel.services.node_config import node_configuration
from panel.services.wings import DaemonConnectionError, NodeClient


class NodeScopedView(AdminApiMixin, APIView):
    def get_node(self, node_id) -> Node:
        node = Node.objects.filter(id=node_id).first()
        if node is None:
            raise NotFound()
        return node


class NodeSystemInformationView(NodeScopedView):
    def get(self, request, node_id):
        node = self.get_node(node_id)
        try:
            return Response(NodeClient(node).system_information())
        except DaemonConnectionError as exc:
            raise DaemonConnectionApiException(status_code=502) from exc


class NodeUtilizationView(NodeScopedView):
    def get(self, request, node_id):
        node = self.get_node(node_id)
        used = node.servers.aggregate(memory=Sum("memory"), disk=Sum("disk"))

        def block(value, maximum, overallocate):
            cap = maximum * (1 + overallocate / 100)
            return {
                "value": value or 0,
                "max": maximum,
                "percent": round(((value or 0) / cap) * 100, 2) if cap else 0,
            }

        return Response(
            {
                "memory": block(used["memory"], node.memory, node.memory_overallocate),
                "disk": block(used["disk"], node.disk, node.disk_overallocate),
            }
        )


class NodeConfigurationView(NodeScopedView):
    permission_classes = NodeScopedView.permission_classes + [RequiresSession]

    def get(self, request, node_id):
        return Response(node_configuration(self.get_node(node_id)))


class NodeDeployTokenView(NodeScopedView):
    """The payload `wings configure` consumes. Finds (or creates) an
    application key scoped to nodes read+write and nothing else."""

    permission_classes = NodeScopedView.permission_classes + [RequiresSession]

    MEMO = "Automatically generated node deployment key."

    def post(self, request, node_id):
        node = self.get_node(node_id)

        acl = {f"r_{resource}": 0 for resource in (
            "servers", "allocations", "users", "locations",
            "eggs", "database_hosts", "server_databases", "nests",
        )}
        acl["r_nodes"] = 3

        key = ApiKey.objects.filter(
            user=request.user, key_type=ApiKey.TYPE_APPLICATION, memo=self.MEMO, **acl
        ).first()
        if key is None:
            secret = "".join(
                secrets.choice(string.ascii_letters + string.digits)
                for _ in range(ApiKey.KEY_LENGTH)
            )
            key = ApiKey.objects.create(
                user=request.user,
                key_type=ApiKey.TYPE_APPLICATION,
                identifier=ApiKey.generate_identifier(ApiKey.TYPE_APPLICATION),
                token=encrypter().encrypt(secret),
                memo=self.MEMO,
                **acl,
            )
        else:
            secret = encrypter().decrypt(key.token)

        activity.log_request(
            request, "admin:node.deploy-token", properties={"node": node.id}
        )
        return Response(
            {
                "node": node.id,
                "token": key.identifier + secret,
                "panel_url": settings.APP_URL,
                "allow_insecure": settings.DEBUG,
            }
        )


class NodeTagSyncView(NodeScopedView):
    kind = "egg"
    event = "admin:node.tags"

    def put(self, request, node_id):
        node = self.get_node(node_id)
        slugs = sync_tags(
            taggable_type="node", taggable_id=node.id, kind=self.kind,
            values=request.data.get("tags"),
        )
        activity.log_request(request, self.event, properties={"tags": slugs})
        return Response({"tags": slugs})


class NodeDeploymentTagSyncView(NodeTagSyncView):
    kind = "deployment"
    event = "admin:node.deployment-tags"


class NodeAllocationExtrasView(NodeScopedView):
    """GET …/allocations/available (unassigned) and …/allocations/ips."""

    def get(self, request, node_id, what):
        node = self.get_node(node_id)
        if what == "available":
            rows = node.allocations.filter(server__isnull=True).order_by("ip", "port")
            return Response(
                [
                    {"id": a.id, "ip": a.ip, "ip_alias": a.ip_alias, "port": a.port}
                    for a in rows
                ]
            )
        if what == "ips":
            ips = sorted(set(node.allocations.values_list("ip", flat=True)))
            return Response({"ips": ips})
        raise NotFound()


class NodeAllocationBulkDeleteView(NodeScopedView):
    def delete(self, request, node_id):
        node = self.get_node(node_id)
        ids = request.data.get("ids")
        ip_block = request.data.get("ip")

        queryset = node.allocations.filter(server__isnull=True)
        if isinstance(ids, list) and ids:
            deleted, _ = queryset.filter(id__in=ids).delete()
        elif ip_block:
            deleted, _ = queryset.filter(ip=ip_block).delete()
        else:
            raise serializers.ValidationError(
                {"ids": ["Provide an id list or an ip block to delete."]}
            )
        return Response({"deleted": deleted}, status=status.HTTP_200_OK)
