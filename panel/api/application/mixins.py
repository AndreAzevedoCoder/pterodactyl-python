from rest_framework.permissions import IsAuthenticated
from rest_framework.throttling import UserRateThrottle

from panel.api.application.permissions import IsApplicationRequest


class ApplicationRateThrottle(UserRateThrottle):
    scope = "application"


class ApplicationApiMixin:
    throttle_classes = [ApplicationRateThrottle]
    permission_classes = [IsAuthenticated, IsApplicationRequest]
