from django.urls import include, path

urlpatterns = [
    path("api/client/", include("panel.api.client.urls")),
    path("api/application/", include("panel.api.application.urls")),
    path("api/remote/", include("panel.api.remote.urls")),
    path("api/admin/", include("panel.api.admin.urls")),
    path("auth/", include("panel.api.auth_urls")),
]
