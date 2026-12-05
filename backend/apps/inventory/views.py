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

import uuid
from datetime import date
from decimal import Decimal

from django.db.models import Count, Prefetch
from rest_framework import mixins
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied

from apps.accounts.authz import branches_for, can

from . import counts
from .models import CountStatus, StockCount, StockCountLine
from .reports import COST_ROW_KEYS, COST_TOTAL_KEYS, variance_report
from .serializers import (
    CountLineInputSerializer, StartCountSerializer, StockCountDetailSerializer,
    StockCountSerializer,
)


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


def _plain(value):
    """Decimals and UUIDs become strings. Money must never travel as a float."""
    if isinstance(value, (Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


class StockCountViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    pagination_class = StandardPagination
    permission_classes = [requires("stock.count")]

    def get_queryset(self):
        queryset = scoped(
            StockCount.objects.select_related(
                "branch", "started_by", "posted_by"),
            self.request.user, "stock.count",
        )
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            if status_filter not in CountStatus.values:
                raise serializers.ValidationError(
                    {"status": "Unknown status."})
            queryset = queryset.filter(status=status_filter)
        return queryset.annotate(lines_counted=Count("lines")).order_by("-id")

    def get_serializer_class(self):
        return StockCountDetailSerializer if self.action == "retrieve" else StockCountSerializer

    def retrieve(self, request, *args, **kwargs):
        return self._detail(request, self.get_object())

    def _detail(self, request, count, http_status=status.HTTP_200_OK):
        count = (
            StockCount.objects.select_related(
                "branch", "started_by", "posted_by")
            .prefetch_related(
                Prefetch(
                    "lines",
                    queryset=StockCountLine.objects.select_related(
                        "ingredient", "counted_by", "count")
                    .order_by("ingredient__name"),
                )
            )
            .get(pk=count.pk)
        )
        return Response(
            StockCountDetailSerializer(
                count, context={"request": request}).data, status=http_status
        )

    def _require(self, request, count, codename):
        # The count is visible to this user, so a missing right is an honest 403.
        if not can(request.user, codename, count.branch):
            raise PermissionDenied()

    def create(self, request):
        serializer = StartCountSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            count = counts.start_count(
                branch=data["branch"], actor=request.user, notes=data["notes"])
        return self._detail(request, count, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="lines")
    def add_line(self, request, public_id=None):
        count = self.get_object()
        serializer = CountLineInputSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            counts.record_count(
                count=count, ingredient=data["ingredient"], quantity=data["quantity"],
                unit=data.get("unit"), actor=request.user,
            )
        return self._detail(request, count, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="post")
    def finalize(self, request, public_id=None):
        count = self.get_object()
        # counters count; managers approve
        self._require(request, count, "waste.approve")
        with domain_errors():
            counts.post_count(count=count, actor=request.user)
        return self._detail(request, count)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, public_id=None):
        count = self.get_object()
        self._require(request, count, "waste.approve")
        with domain_errors():
            counts.cancel_count(count=count, actor=request.user)
        return self._detail(request, count)


def _report_date(request, name):
    raw = request.query_params.get(name)
    if not raw:
        raise serializers.ValidationError(
            {name: "This query parameter is required (YYYY-MM-DD)."})
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise serializers.ValidationError({name: "Use the format YYYY-MM-DD."})


class StockVarianceReportView(APIView):
    permission_classes = [requires("analytics.view")]

    def get(self, request):
        branch_id = uuid_param(request, "branch")
        if not branch_id:
            raise serializers.ValidationError(
                {"branch": "This query parameter is required."})
        # Same rule as everywhere: a branch you may not analyze does not exist for you.
        branch = branches_for(request.user, "analytics.view").filter(
            public_id=branch_id).first()
        if branch is None:
            raise NotFound()
        start, end = _report_date(request, "from"), _report_date(request, "to")
        if end < start:
            raise serializers.ValidationError(
                {"to": "Must not be before 'from'."})
        if (end - start).days > 366:
            raise serializers.ValidationError(
                {"to": "A report can cover at most 367 days."})

        report = variance_report(branch, start, end)
        if not can(request.user, "cost.view", branch):
            for row in report["rows"]:
                for key in COST_ROW_KEYS:
                    row.pop(key, None)
            for key in COST_TOTAL_KEYS:
                report["totals"].pop(key, None)
        return Response(
            _plain({"branch": branch.public_id,
                   "from": start, "to": end, **report})
        )
