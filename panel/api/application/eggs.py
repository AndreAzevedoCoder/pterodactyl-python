"""
/api/application/eggs and /api/application/tags — read-only. Nests are gone in
2.x; tags carry the grouping (and keep a legacy_nest_id filter so old billing
integrations can still resolve their nest ids).
"""

from rest_framework import mixins, viewsets
from rest_framework.filters import SearchFilter

from panel.api.application.mixins import ApplicationApiMixin
from panel.api.application.serializers import AdminEggSerializer, TagSerializer
from panel.core.models import Egg, Tag


class EggViewSet(
    ApplicationApiMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    acl_resource = "eggs"
    serializer_class = AdminEggSerializer
    filter_backends = [SearchFilter]
    search_fields = ["name", "author", "uuid"]

    def get_queryset(self):
        queryset = Egg.objects.prefetch_related("variables").order_by("id")
        tag = self.request.query_params.get("tag")
        if tag:
            slugs = [slug.strip().lower() for slug in tag.split(",") if slug.strip()]
            queryset = queryset.filter(
                id__in=Tag.objects.filter(slug__in=slugs).values_list(
                    "taggables__taggable_id", flat=True
                ).filter(taggables__taggable_type="egg")
            )
        return queryset


class TagViewSet(
    ApplicationApiMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    acl_resource = "eggs"  # tags reuse the eggs ACL resource
    serializer_class = TagSerializer
    filter_backends = [SearchFilter]
    search_fields = ["name", "slug"]

    def get_queryset(self):
        queryset = Tag.objects.order_by("id")
        legacy_nest_id = self.request.query_params.get("legacy_nest_id")
        if legacy_nest_id:
            queryset = queryset.filter(legacy_nest_id=legacy_nest_id)
        return queryset
