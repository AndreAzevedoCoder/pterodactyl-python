"""
URL map for /api/admin.
"""

from django.urls import include, path
from rest_framework.routers import SimpleRouter

from panel.api.admin import (
    api_keys,
    database_hosts,
    eggs,
    misc,
    mounts,
    nodes,
    panel_settings,
    servers,
    tags,
)

router = SimpleRouter(trailing_slash=False)
router.register("eggs", eggs.AdminEggViewSet, basename="admin-eggs")
router.register("tags", tags.AdminTagViewSet, basename="admin-tags")
router.register("mounts", mounts.AdminMountViewSet, basename="admin-mounts")
router.register(
    "database-hosts", database_hosts.AdminDatabaseHostViewSet, basename="admin-database-hosts"
)
router.register("api-keys", api_keys.AdminApiKeyViewSet, basename="admin-api-keys")
router.register("activity", misc.AdminActivityViewSet, basename="admin-activity")

urlpatterns = [
    path("eggs/import", eggs.EggImportView.as_view()),
    path("eggs/<int:egg_id>/variables/reorder", eggs.EggVariableReorderView.as_view()),
    path(
        "eggs/<int:egg_id>/variables/<int:variable_id>",
        eggs.EggVariableDetailView.as_view(),
    ),

    path("users/<int:user_id>/disable-2fa", misc.DisableUserTwoFactorView.as_view()),

    path("nodes/<int:node_id>/system-information", nodes.NodeSystemInformationView.as_view()),
    path("nodes/<int:node_id>/utilization", nodes.NodeUtilizationView.as_view()),
    path("nodes/<int:node_id>/configuration", nodes.NodeConfigurationView.as_view()),
    path("nodes/<int:node_id>/deploy-token", nodes.NodeDeployTokenView.as_view()),
    path("nodes/<int:node_id>/tags", nodes.NodeTagSyncView.as_view()),
    path("nodes/<int:node_id>/deployment-tags", nodes.NodeDeploymentTagSyncView.as_view()),
    path("nodes/<int:node_id>/allocations/bulk", nodes.NodeAllocationBulkDeleteView.as_view()),
    path("nodes/<int:node_id>/allocations/<str:what>", nodes.NodeAllocationExtrasView.as_view()),

    path("servers/<int:server_id>/transfer", servers.TransferView.as_view()),
    path("servers/<int:server_id>/mounts", servers.ServerMountView.as_view()),
    path("servers/<int:server_id>/mounts/<int:mount_id>", servers.ServerMountView.as_view()),

    path("settings", panel_settings.SettingsView.as_view()),
    path("settings/general", panel_settings.GeneralSettingsView.as_view()),
    path("settings/mail", panel_settings.MailSettingsView.as_view()),
    path("settings/mail/test", panel_settings.TestMailView.as_view()),
    path("settings/advanced", panel_settings.AdvancedSettingsView.as_view()),

    path("", include(router.urls)),
]
