from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from apps.accounts.permissions import requires
from apps.core.pagination import StandardPagination

from .models import MenuItem
from .serializers import MenuItemSerializer


class MenuItemViewSet(viewsets.ModelViewSet):
    serializer_class = MenuItemSerializer
    lookup_field = "public_id"
    http_method_names = ["get", "post", "patch", "head", "options"]
    pagination_class = StandardPagination

    def get_queryset(self):
        return (
            MenuItem.objects.filter(
                organization_id=self.request.user.organization_id)
            .select_related("category")
            .order_by("name")
        )

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated()]
        return [requires("menu.edit", org_wide=True)()]

    def perform_create(self, serializer):
        serializer.save(organization=self.request.user.organization)
