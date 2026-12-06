from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from apps.accounts.permissions import requires
from apps.core.pagination import StandardPagination

from .models import MenuItem
from .serializers import MenuItemSerializer
from apps.audit import services as audit

BRANCH_FIELDS = ["name", "code", "address",
                 "phone", "timezone", "is_active", "settings"]

MENU_FIELDS = ["name", "description",
               "category", "base_price", "is_active"]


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
        item = serializer.save(organization=self.request.user.organization)
        audit.record(
            action="menu_item.created", actor=self.request.user, organization=item.organization,
            obj=item, summary=f"{item.name} added to the menu",
            after=audit.snapshot(item, MENU_FIELDS),
        )

    def perform_update(self, serializer):
        before = audit.snapshot(serializer.instance, MENU_FIELDS)
        item = serializer.save()
        changes = audit.diff(before, audit.snapshot(item, MENU_FIELDS))
        if changes:
            audit.record(
                action="menu_item.updated", actor=self.request.user, organization=item.organization,
                obj=item, summary=f"{item.name} updated", before=changes[0], after=changes[1],
            )
