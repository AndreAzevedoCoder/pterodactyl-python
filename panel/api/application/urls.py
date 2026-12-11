"""
URL map for /api/application.
"""

from django.urls import include, path, re_path
from rest_framework.routers import SimpleRouter

from panel.api.application import databases, eggs, locations, nodes, servers, users

router = SimpleRouter(trailing_slash=False)
router.register("users", users.AdminUserViewSet, basename="application-users")
router.register("locations", locations.LocationViewSet, basename="application-locations")
router.register(
    r"nodes/(?P<node_id>\d+)/allocations",
    nodes.NodeAllocationViewSet,
    basename="application-node-allocations",
)
router.register("nodes", nodes.NodeViewSet, basename="application-nodes")
router.register("eggs", eggs.EggViewSet, basename="application-eggs")
router.register("tags", eggs.TagViewSet, basename="application-tags")
router.register(
    r"servers/(?P<server_id>\d+)/databases",
    databases.AdminServerDatabaseViewSet,
    basename="application-server-databases",
)
router.register("servers", servers.AdminServerViewSet, basename="application-servers")

urlpatterns = [
    re_path(
        r"^servers/(?P<pk>\d+)/(?P<force>force)$",
        servers.AdminServerViewSet.as_view({"delete": "destroy"}),
    ),
    path("", include(router.urls)),
]
