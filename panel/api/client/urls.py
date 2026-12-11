"""
URL map for /api/client: DRF routers, with nested resources registered under
a regex prefix carrying the ``server_id`` kwarg.
"""

from django.urls import include, path
from rest_framework.routers import SimpleRouter

from panel.api.client import (
    account,
    activity,
    backups,
    databases,
    files,
    network,
    schedules,
    servers,
    subusers,
)

router = SimpleRouter(trailing_slash=False)
SERVER = r"servers/(?P<server_id>[^/.]+)"

router.register("account/api-keys", account.ApiKeyViewSet, basename="api-keys")
router.register("account/ssh-keys", account.SSHKeyViewSet, basename="ssh-keys")
router.register("account/activity", account.AccountActivityViewSet, basename="account-activity")

router.register(rf"{SERVER}/activity", activity.ServerActivityViewSet, basename="server-activity")
router.register(rf"{SERVER}/backups", backups.BackupViewSet, basename="server-backups")
router.register(rf"{SERVER}/databases", databases.DatabaseViewSet, basename="server-databases")
router.register(rf"{SERVER}/schedules", schedules.ScheduleViewSet, basename="server-schedules")
router.register(
    rf"{SERVER}/schedules/(?P<schedule_id>\d+)/tasks",
    schedules.TaskViewSet,
    basename="server-schedule-tasks",
)
router.register(rf"{SERVER}/network/allocations", network.AllocationViewSet, basename="server-allocations")
router.register(rf"{SERVER}/users", subusers.SubuserViewSet, basename="server-subusers")
router.register(rf"{SERVER}/files", files.FileViewSet, basename="server-files")
router.register("servers", servers.ServerViewSet, basename="servers")

urlpatterns = [
    path("permissions", servers.PermissionCatalogView.as_view()),
    path("account", account.AccountView.as_view()),
    path("account/email", account.UpdateEmailView.as_view()),
    path("account/password", account.UpdatePasswordView.as_view()),
    path("account/avatar", account.AvatarView.as_view()),
    path("account/two-factor", account.TwoFactorView.as_view()),
    path("account/two-factor/disable", account.TwoFactorDisableView.as_view()),
    path("", include(router.urls)),
]
