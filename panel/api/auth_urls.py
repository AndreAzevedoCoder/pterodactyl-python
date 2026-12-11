from django.urls import path

from panel.api import auth_views

urlpatterns = [
    path("login", auth_views.LoginView.as_view()),
    path("login/checkpoint", auth_views.LoginCheckpointView.as_view()),
    path("logout", auth_views.LogoutView.as_view()),
    path("password", auth_views.RequestPasswordResetView.as_view()),
    path("password/reset", auth_views.ResetPasswordView.as_view()),
]
