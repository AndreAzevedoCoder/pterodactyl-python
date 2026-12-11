"""
/api/application/locations.
"""

from rest_framework import viewsets
from rest_framework.filters import SearchFilter

from panel.api.application.mixins import ApplicationApiMixin
from panel.api.application.serializers import LocationSerializer
from panel.api.exceptions import DisplayException
from panel.core.models import Location


class LocationViewSet(ApplicationApiMixin, viewsets.ModelViewSet):
    acl_resource = "locations"
    serializer_class = LocationSerializer
    queryset = Location.objects.order_by("id")
    filter_backends = [SearchFilter]
    search_fields = ["short", "long"]
    http_method_names = ["get", "post", "patch", "put", "delete"]

    def perform_destroy(self, location):
        if location.nodes.exists():
            raise DisplayException("Cannot delete a location that has nodes assigned to it.")
        location.delete()
