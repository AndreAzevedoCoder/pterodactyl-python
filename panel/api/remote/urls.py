"""
URL map for /api/remote (Wings → panel), mirroring routes/api-remote.php.
"""

from django.urls import path

from panel.api.remote import activity, backups, servers, sftp

urlpatterns = [
    path("servers", servers.ServerListView.as_view()),
    path("servers/reset", servers.ServerResetStateView.as_view()),
    path("servers/<str:uuid>", servers.ServerDetailView.as_view()),
    path("servers/<str:uuid>/install", servers.ServerInstallView.as_view()),
    path("servers/<str:uuid>/transfer/failure", servers.TransferFailureView.as_view()),
    path("servers/<str:uuid>/transfer/success", servers.TransferSuccessView.as_view()),
    path("sftp/auth", sftp.SftpAuthView.as_view()),
    path("activity", activity.ActivityView.as_view()),
    path("backups/<str:uuid>", backups.BackupView.as_view()),
    path("backups/<str:uuid>/restore", backups.BackupRestoreView.as_view()),
]
