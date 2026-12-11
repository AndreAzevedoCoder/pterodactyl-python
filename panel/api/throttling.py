from rest_framework.throttling import UserRateThrottle


class ClientRateThrottle(UserRateThrottle):
    scope = "client"


class AccountEmailThrottle(UserRateThrottle):
    scope = "account-email"
