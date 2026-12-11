"""
Automatic deployment: picking a viable node and a free allocation for a new
server, ported from NodeBuilder/AllocationBuilder.

Tag semantics:
* A node's **egg tags** say which games it accepts. A node with no egg tags
  accepts every egg; otherwise at least one tag must match (OR).
* A node's **deployment tags** are reservations. Every reservation on the node
  must be named by the deploy, and every named tag must be reserved on the
  node (exact-set match). A deploy without tags only matches unreserved nodes.
"""

import re

from django.db.models import ExpressionWrapper, F, FloatField, Q, Sum
from django.db.models.functions import Coalesce

from panel.api.exceptions import DisplayException
from panel.core.models import Allocation, Node, Taggable

PORT_RANGE = re.compile(r"^(\d{4,5})-(\d{4,5})$")
PORT_RANGE_LIMIT = 1000


class NoViableNode(DisplayException):
    def __init__(self):
        super().__init__(
            "No nodes satisfying the requirements specified for automatic deployment could be found."
        )


class NoViableAllocation(DisplayException):
    def __init__(self):
        super().__init__(
            "No allocations satisfying the requirements for automatic deployment were found."
        )


def _node_ids_with_tag_kind(kind: str):
    return Taggable.objects.filter(taggable_type="node", kind=kind)


def viable_nodes(memory: int, disk: int, *, location_ids=None,
                 egg_tag_slugs=None, deploy_tags=None):
    queryset = (
        Node.objects.filter(public=1)
        .annotate(
            sum_memory=Coalesce(Sum("servers__memory"), 0),
            sum_disk=Coalesce(Sum("servers__disk"), 0),
        )
        .annotate(
            memory_cap=ExpressionWrapper(
                F("memory") * (1 + F("memory_overallocate") / 100.0),
                output_field=FloatField(),
            ),
            disk_cap=ExpressionWrapper(
                F("disk") * (1 + F("disk_overallocate") / 100.0),
                output_field=FloatField(),
            ),
        )
        .filter(sum_memory__lte=F("memory_cap") - memory)
        .filter(sum_disk__lte=F("disk_cap") - disk)
    )

    if location_ids:
        queryset = queryset.filter(location_id__in=location_ids)

    tagged_node_ids = set(
        _node_ids_with_tag_kind("egg").values_list("taggable_id", flat=True)
    )
    if egg_tag_slugs is not None and tagged_node_ids:
        accepting = set(
            _node_ids_with_tag_kind("egg")
            .filter(tag__slug__in=egg_tag_slugs)
            .values_list("taggable_id", flat=True)
        )
        # Untagged nodes accept everything; tagged nodes need an overlap.
        queryset = queryset.filter(
            Q(id__in=accepting) | ~Q(id__in=tagged_node_ids)
        )

    deploy_tags = list(deploy_tags or [])
    reservations = _node_ids_with_tag_kind("deployment")
    reserved_outside = set(
        reservations.exclude(tag__slug__in=deploy_tags).values_list(
            "taggable_id", flat=True
        )
    )
    queryset = queryset.exclude(id__in=reserved_outside)
    for slug in deploy_tags:
        holders = set(
            reservations.filter(tag__slug=slug).values_list("taggable_id", flat=True)
        )
        queryset = queryset.filter(id__in=holders)

    return queryset


def parse_ports(entries) -> tuple[list[int], list[tuple[int, int]]]:
    """Digit entries are single ports; "NNNN-NNNNN" entries are ranges; other
    strings are silently ignored (matching the PHP behavior)."""
    ports, ranges = [], []
    for entry in entries or []:
        text = str(entry)
        if text.isdigit():
            ports.append(int(text))
            continue
        matched = PORT_RANGE.match(text)
        if matched:
            start, end = int(matched.group(1)), int(matched.group(2))
            if end - start > PORT_RANGE_LIMIT:
                raise DisplayException(
                    "Adding more than 1000 ports in a single range at once is not supported."
                )
            ranges.append((start, end))
    return ports, ranges


def select_allocation(nodes, *, ports=None, dedicated_ip=False) -> Allocation:
    node_ids = list(nodes.values_list("id", flat=True))
    if not node_ids:
        raise NoViableNode()

    queryset = Allocation.objects.filter(node_id__in=node_ids, server__isnull=True)

    single_ports, ranges = parse_ports(ports)
    if single_ports or ranges:
        condition = Q(port__in=single_ports) if single_ports else Q(pk__in=[])
        for start, end in ranges:
            condition |= Q(port__gte=start, port__lte=end)
        queryset = queryset.filter(condition)

    if dedicated_ip:
        used_pairs = set(
            Allocation.objects.filter(
                node_id__in=node_ids, server__isnull=False
            ).values_list("node_id", "ip")
        )
        queryset = queryset.exclude(
            id__in=[
                a.id
                for a in queryset.only("id", "node_id", "ip")
                if (a.node_id, a.ip) in used_pairs
            ]
        )

    allocation = queryset.order_by("?").first()
    if allocation is None:
        raise NoViableAllocation()
    return allocation
