from rest_framework import status, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from django.shortcuts import get_object_or_404


from apps.accounts.permissions import requires
from apps.core.pagination import StandardPagination
from apps.core.api import domain_errors
from . import services


from .models import MenuItem
from .serializers import MenuItemSerializer, BranchPriceSerializer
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


class BranchPriceView(APIView):
    permission_classes = [requires("menu.edit")]

    def post(self, request, public_id):
        item = get_object_or_404(
            MenuItem, public_id=public_id, organization_id=request.user.organization_id
        )
        serializer = BranchPriceSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            entry = services.set_branch_price(
                branch=data["branch"], menu_item=item, price=data["price"],
                expected_current_price=data["expected_current_price"],
                reason=data["reason"], actor=request.user,
            )
        return Response(
            {
                "branch": str(data["branch"].public_id),
                "menu_item": str(item.public_id),
                "previous_price": str(data["expected_current_price"]),
                "price": str(entry.price),
            },
            status=status.HTTP_200_OK,
        )
