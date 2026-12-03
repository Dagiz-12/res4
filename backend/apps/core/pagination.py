from rest_framework.pagination import CursorPagination, PageNumberPagination


class StandardPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 200  # a client can't ask for a million rows


class LedgerCursorPagination(CursorPagination):
    page_size = 50
    ordering = "-id"  # newest first; must be unique and never change
