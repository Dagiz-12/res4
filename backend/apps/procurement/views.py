from decimal import ROUND_HALF_UP, Decimal

from django.db.models import DecimalField, ExpressionWrapper, F, OuterRef, Prefetch, Subquery, Sum
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authz import branches_for, can
from apps.accounts.permissions import requires
from apps.accounts.scoping import scoped
from apps.audit import services as audit
from apps.core.api import date_range, domain_errors, plain, uuid_param
from apps.core.pagination import StandardPagination

from . import reports, services
from .models import (
    GoodsReceipt, GoodsReceiptLine, PurchaseOrder, PurchaseOrderLine, PurchaseStatus, Supplier,
    SupplierItem, SupplierPrice,
)
from .serializers import (
    CreatePurchaseOrderSerializer, GoodsReceiptDetailSerializer, GoodsReceiptSerializer,
    PurchaseOrderDetailSerializer, PurchaseOrderSerializer, ReasonSerializer,
    ReceiveGoodsSerializer, SetPriceSerializer, SupplierItemInputSerializer,
    SupplierItemSerializer, SupplierPriceSerializer, SupplierSerializer,
)

SUPPLIER_FIELDS = ["name", "contact_name", "phone", "email",
                   "address", "payment_terms", "notes", "is_active"]
RATIO = Decimal("0.0001")


class SupplierViewSet(viewsets.ModelViewSet):
    serializer_class = SupplierSerializer
    lookup_field = "public_id"
    http_method_names = ["get", "post", "patch", "head", "options"]
    pagination_class = StandardPagination

    def get_queryset(self):
        return Supplier.objects.filter(organization_id=self.request.user.organization_id).order_by("name")

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [requires("supplier.view")()]
        return [requires("supplier.manage", org_wide=True)()]

    def perform_create(self, serializer):
        supplier = serializer.save(organization=self.request.user.organization)
        audit.record(
            action="supplier.created", actor=self.request.user, organization=supplier.organization,
            obj=supplier, summary=f"Supplier {supplier.name} added",
            after=audit.snapshot(supplier, SUPPLIER_FIELDS),
        )

    def perform_update(self, serializer):
        before = audit.snapshot(serializer.instance, SUPPLIER_FIELDS)
        supplier = serializer.save()
        changes = audit.diff(before, audit.snapshot(supplier, SUPPLIER_FIELDS))
        if changes:
            audit.record(
                action="supplier.updated", actor=self.request.user, organization=supplier.organization,
                obj=supplier, summary=f"Supplier {supplier.name} updated",
                before=changes[0], after=changes[1],
            )


def _items(user):
    latest = Subquery(
        SupplierPrice.objects.filter(supplier_item=OuterRef(
            "pk")).order_by("-id").values("price")[:1]
    )
    return (
        SupplierItem.objects.filter(
            supplier__organization_id=user.organization_id)
        .select_related("supplier", "ingredient")
        .annotate(latest_price=latest)
    )


class SupplierItemViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    serializer_class = SupplierItemSerializer
    pagination_class = StandardPagination

    def get_permissions(self):
        if self.action in ("list", "retrieve", "prices"):
            return [requires("supplier.view")()]
        return [requires("supplier.manage", org_wide=True)()]

    def get_queryset(self):
        queryset = _items(self.request.user)
        supplier = uuid_param(self.request, "supplier")
        if supplier:
            queryset = queryset.filter(supplier__public_id=supplier)
        ingredient = uuid_param(self.request, "ingredient")
        if ingredient:
            queryset = queryset.filter(ingredient__public_id=ingredient)
        if self.request.query_params.get("active") == "true":
            queryset = queryset.filter(
                is_active=True, supplier__is_active=True)
        return queryset.order_by("supplier__name", "ingredient__name", "pack_quantity")

    def _present(self, request, item, http_status=status.HTTP_200_OK):
        fresh = _items(request.user).get(pk=item.pk)
        return Response(SupplierItemSerializer(fresh).data, status=http_status)

    def create(self, request):
        serializer = SupplierItemInputSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            item = services.add_supplier_item(
                supplier=data["supplier"], ingredient=data["ingredient"],
                pack_quantity=data["pack_quantity"], pack_unit=data["pack_unit"],
                price=data["price"], description=data["description"], actor=request.user,
            )
        return self._present(request, item, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="price")
    def price(self, request, public_id=None):
        item = self.get_object()
        serializer = SetPriceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            services.set_price(
                supplier_item=item, price=serializer.validated_data["price"],
                note=serializer.validated_data["note"], actor=request.user,
            )
        return self._present(request, item)

    @action(detail=True, methods=["get"], url_path="prices")
    def prices(self, request, public_id=None):
        item = self.get_object()
        rows = list(item.prices.select_related(
            "recorded_by").order_by("-id")[:200])
        for index, row in enumerate(rows):
            older = rows[index + 1] if index + 1 < len(rows) else None
            row.change_pct = (
                None if older is None or older.price <= 0
                else ((row.price - older.price) / older.price).quantize(RATIO, ROUND_HALF_UP)
            )
        return Response(SupplierPriceSerializer(rows, many=True).data)


# ---------- purchase orders ----------

def _purchase_orders():
    value = ExpressionWrapper(
        F("lines__packs_ordered") * F("lines__unit_price"),
        output_field=DecimalField(max_digits=34, decimal_places=9),
    )
    return PurchaseOrder.objects.select_related(
        "branch", "supplier", "created_by", "ordered_by"
    ).annotate(order_total=Sum(value))


class PurchaseOrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    pagination_class = StandardPagination

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [requires("supplier.view")()]
        if self.action == "create":
            return [requires("purchase.draft")()]
        # place, cancel, close: checked per branch below
        return [requires("supplier.manage")()]

    def get_queryset(self):
        queryset = scoped(_purchase_orders(),
                          self.request.user, "supplier.view")
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        supplier = uuid_param(self.request, "supplier")
        if supplier:
            queryset = queryset.filter(supplier__public_id=supplier)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            if status_filter not in PurchaseStatus.values:
                raise serializers.ValidationError(
                    {"status": "Unknown status."})
            queryset = queryset.filter(status=status_filter)
        return queryset.order_by("-id")

    def get_serializer_class(self):
        return PurchaseOrderDetailSerializer if self.action == "retrieve" else PurchaseOrderSerializer

    def retrieve(self, request, *args, **kwargs):
        return self._detail(self.get_object())

    def _detail(self, order, http_status=status.HTTP_200_OK):
        fresh = (
            _purchase_orders()
            .prefetch_related(
                Prefetch(
                    "lines",
                    queryset=PurchaseOrderLine.objects.select_related(
                        "supplier_item__ingredient").order_by("id"),
                ),
                Prefetch("receipts", queryset=GoodsReceipt.objects.order_by("id")),
            )
            .get(pk=order.pk)
        )
        return Response(PurchaseOrderDetailSerializer(fresh).data, status=http_status)

    def _require_manage(self, request, order):
        # The order is visible to this user (it came from the scoped queryset), so a
        # missing right is an honest 403 rather than a 404.
        if not can(request.user, "supplier.manage", order.branch):
            raise PermissionDenied()

    def create(self, request):
        serializer = CreatePurchaseOrderSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            order = services.create_purchase_order(
                branch=data["branch"], supplier=data["supplier"], actor=request.user,
                lines=[{"supplier_item": line["supplier_item"],
                        "packs": line["packs"]} for line in data["lines"]],
                expected_at=data.get("expected_at"), notes=data["notes"],
            )
        return self._detail(order, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="place")
    def place(self, request, public_id=None):
        order = self.get_object()
        self._require_manage(request, order)
        with domain_errors():
            services.place_order(purchase_order=order, actor=request.user)
        return self._detail(order)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, public_id=None):
        order = self.get_object()
        self._require_manage(request, order)
        serializer = ReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            services.cancel_purchase_order(
                purchase_order=order, reason=serializer.validated_data["reason"], actor=request.user
            )
        return self._detail(order)

    @action(detail=True, methods=["post"], url_path="close")
    def close(self, request, public_id=None):
        order = self.get_object()
        self._require_manage(request, order)
        serializer = ReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            services.close_purchase_order(
                purchase_order=order, reason=serializer.validated_data["reason"], actor=request.user
            )
        return self._detail(order)


# ---------- goods receipts ----------

def _receipts():
    return GoodsReceipt.objects.select_related("branch", "supplier", "purchase_order", "received_by")


class GoodsReceiptViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    pagination_class = StandardPagination

    def get_permissions(self):
        if self.action == "create":
            return [requires("stock.receive")()]
        return [requires("supplier.view")()]

    def get_queryset(self):
        queryset = scoped(_receipts(), self.request.user, "supplier.view")
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        supplier = uuid_param(self.request, "supplier")
        if supplier:
            queryset = queryset.filter(supplier__public_id=supplier)
        invoice = self.request.query_params.get("invoice")
        if invoice:
            queryset = queryset.filter(
                invoice_number=invoice.strip().upper()[:60])
        return queryset.order_by("-id")

    def get_serializer_class(self):
        return GoodsReceiptDetailSerializer if self.action == "retrieve" else GoodsReceiptSerializer

    def retrieve(self, request, *args, **kwargs):
        return self._detail(self.get_object())

    def _detail(self, receipt, http_status=status.HTTP_200_OK):
        fresh = _receipts().prefetch_related(
            Prefetch(
                "lines",
                queryset=GoodsReceiptLine.objects.select_related(
                    "supplier_item__ingredient").order_by("id"),
            )
        ).get(pk=receipt.pk)
        return Response(GoodsReceiptDetailSerializer(fresh).data, status=http_status)

    def create(self, request):
        serializer = ReceiveGoodsSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            receipt, created = services.receive_goods(
                branch=data["branch"], supplier=data["supplier"], actor=request.user,
                purchase_order=data.get("purchase_order"), invoice_number=data["invoice_number"],
                notes=data["notes"], client_ref=data.get("client_ref"),
                lines=[
                    {"supplier_item": line["supplier_item"],
                        "packs": line["packs"], "unit_price": line["unit_price"]}
                    for line in data["lines"]
                ],
            )
        return self._detail(receipt, status.HTTP_201_CREATED if created else status.HTTP_200_OK)


# ---------- reports ----------

class PriceDriftView(APIView):
    permission_classes = [requires("supplier.view")]

    def get(self, request):
        start, end = date_range(request)
        report = reports.price_drift(
            request.user.organization, start, end,
            include_unchanged=request.query_params.get(
                "include_unchanged") == "true",
        )
        return Response(plain({"from": start, "to": end, **report}))


class BestPricesView(APIView):
    permission_classes = [requires("supplier.view")]

    def get(self, request):
        report = reports.best_prices(
            request.user.organization, uuid_param(request, "ingredient"))
        return Response(plain(report))


class SupplierScorecardView(APIView):
    permission_classes = [requires("supplier.view")]

    def get(self, request):
        start, end = date_range(request)
        branches = branches_for(request.user, "supplier.view")
        report = reports.supplier_scorecards(
            request.user.organization, branches, start, end)
        return Response(plain({"from": start, "to": end, **report}))
