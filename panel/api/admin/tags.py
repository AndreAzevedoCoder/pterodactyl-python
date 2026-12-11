"""
/api/admin/tags — tag CRUD plus the sync endpoints that attach tags to eggs
and nodes. A node holds two independent tag sets distinguished by the pivot
``kind``: 'egg' (games it accepts) and 'deployment' (reservations) — the same
tag may never be on one node as both kinds.
"""

from django.db import transaction
from rest_framework import serializers, viewsets
from rest_framework.filters import SearchFilter

from panel.api.admin.mixins import AdminApiMixin
from panel.api.application.serializers import TagSerializer
from panel.api.exceptions import DisplayException
from panel.core import activity
from panel.core.models import Tag, Taggable


def sync_tags(*, taggable_type: str, taggable_id: int, kind: str, values) -> list[str]:
    """Full-replacement sync. Each value may be an existing tag id, an
    existing slug, or a new tag name (created on the fly). Numeric values that
    match no tag are stale legacy nest ids and are silently dropped."""
    if not isinstance(values, list):
        raise serializers.ValidationError({"tags": ["A tags list is required."]})

    cleaned = []
    for value in values:
        text = str(value).strip()
        if text and text not in cleaned:
            cleaned.append(text)

    with transaction.atomic():
        resolved = []
        for value in cleaned:
            tag = Tag.objects.filter(slug=value.lower()).first()
            if tag is None and value.isdigit():
                tag = Tag.objects.filter(id=int(value)).first()
                if tag is None:
                    continue  # stale legacy nest id: drop silently
            if tag is None:
                tag = Tag.objects.create(name=value, slug=value.lower())
            if tag not in resolved:
                resolved.append(tag)

        if taggable_type == "node":
            other_kind = "deployment" if kind == "egg" else "egg"
            conflicts = Taggable.objects.filter(
                taggable_type="node", taggable_id=taggable_id, kind=other_kind,
                tag__in=resolved,
            ).select_related("tag")
            if conflicts.exists():
                names = ", ".join(sorted(c.tag.name for c in conflicts))
                raise serializers.ValidationError(
                    {"tags": [f"These tags are already on the node as the other kind: {names}."]}
                )

        Taggable.objects.filter(
            taggable_type=taggable_type, taggable_id=taggable_id, kind=kind
        ).delete()
        for tag in resolved:
            Taggable.objects.create(
                tag=tag, kind=kind, taggable_type=taggable_type, taggable_id=taggable_id
            )

    return sorted(tag.slug for tag in resolved)


class TagWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tag
        fields = ["name", "slug", "color"]

    def validate_slug(self, value):
        value = value.lower()
        if value.isdigit():
            raise serializers.ValidationError(
                "Purely numeric slugs are reserved for legacy nest id resolution."
            )
        queryset = Tag.objects.filter(slug=value)
        if self.instance:
            queryset = queryset.exclude(id=self.instance.id)
        if queryset.exists():
            raise serializers.ValidationError("This slug is already in use.")
        return value


class AdminTagViewSet(AdminApiMixin, viewsets.ModelViewSet):
    queryset = Tag.objects.order_by("id")
    filter_backends = [SearchFilter]
    search_fields = ["name", "slug"]
    http_method_names = ["get", "post", "put", "patch", "delete"]

    def get_serializer_class(self):
        if self.action in ("create", "update", "partial_update"):
            return TagWriteSerializer
        return TagSerializer

    def perform_create(self, serializer):
        tag = serializer.save()
        activity.log_request(self.request, "admin:tag.create", properties={"slug": tag.slug})

    def perform_update(self, serializer):
        tag = serializer.save()
        activity.log_request(self.request, "admin:tag.update", properties={"slug": tag.slug})

    def perform_destroy(self, tag):
        if tag.taggables.exists() and tag.legacy_nest_id is not None:
            raise DisplayException(
                "Tags migrated from legacy nests cannot be deleted while they are in use."
            )
        slug = tag.slug
        tag.delete()
        activity.log_request(self.request, "admin:tag.delete", properties={"slug": slug})
