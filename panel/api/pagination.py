from rest_framework.pagination import PageNumberPagination


class PanelPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "per_page"
    max_page_size = 100


class ActivityPagination(PanelPagination):
    page_size = 25


class BackupPagination(PanelPagination):
    page_size = 20
    max_page_size = 50
