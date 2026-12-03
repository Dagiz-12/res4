from rest_framework import serializers, status, viewsets
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import requires
from apps.accounts.scoping import scoped
from apps.core.api import domain_errors, uuid_param
from apps.core.pagination import LedgerCursorPagination, StandardPagination

from .models import BranchStock, Ingredient, MovementType, StockMovement
from .serializers import (
    BranchStockSerializer, IngredientSerializer, MovementSerializer, ReceiveStockSerializer,
)
from .services import receive_stock


class IngredientViewSet(viewsets.ModelViewSet):
    serializer_class = IngredientSerializer
    lookup_field = "public_id"
    http_method_names = ["get", "post", "patch", "head", "options"]
    pagination_class = StandardPagination

    def get_queryset(self):
        return Ingredient.objects.filter(
            organization_id=self.request.user.organization_id
        ).order_by("name")

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [requires("stock.view")()]
        return [requires("ingredient.manage", org_wide=True)()]

    def perform_create(self, serializer):
        serializer.save(organization=self.request.user.organization)


class StockLevelView(ListAPIView):
    serializer_class = BranchStockSerializer
    permission_classes = [requires("stock.view")]
    pagination_class = StandardPagination

    def get_queryset(self):
        queryset = scoped(
            BranchStock.objects.select_related("branch", "ingredient"),
            self.request.user, "stock.view",
        )
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        ingredient = uuid_param(self.request, "ingredient")
        if ingredient:
            queryset = queryset.filter(ingredient__public_id=ingredient)
        return queryset.order_by("ingredient__name", "branch__name")


class MovementListView(ListAPIView):
    serializer_class = MovementSerializer
    permission_classes = [requires("stock.view")]
    pagination_class = LedgerCursorPagination

    def get_queryset(self):
        queryset = scoped(
            StockMovement.objects.select_related(
                "branch", "ingredient", "created_by"),
            self.request.user, "stock.view",
        )
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        ingredient = uuid_param(self.request, "ingredient")
        if ingredient:
            queryset = queryset.filter(ingredient__public_id=ingredient)
        movement_type = self.request.query_params.get("movement_type")
        if movement_type:
            if movement_type not in MovementType.values:
                raise serializers.ValidationError(
                    {"movement_type": "Unknown movement type."})
            queryset = queryset.filter(movement_type=movement_type)
        return queryset


class ReceiveStockView(APIView):
    permission_classes = [requires("stock.receive")]

    def post(self, request):
        serializer = ReceiveStockSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        reference = data.get("reference", "")
        with domain_errors():
            movement = receive_stock(
                branch=data["branch"],
                ingredient=data["ingredient"],
                quantity=data["quantity"],
                unit_cost=data["unit_cost"],
                unit=data.get("unit"),
                actor=request.user,
                reference_type="invoice" if reference else "",
                reference_id=reference,
            )
        return Response(
            MovementSerializer(movement, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )
