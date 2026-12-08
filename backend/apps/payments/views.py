from django.shortcuts import get_object_or_404 as django_get_object_or_404
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authz import branches_for
from apps.accounts.permissions import requires
from apps.accounts.scoping import scoped
from apps.core.api import domain_errors, uuid_param
from apps.core.money import quantize_money
from apps.core.pagination import LedgerCursorPagination, StandardPagination
from apps.orders.models import Order
from apps.orders.serializers import OrderSerializer
from decimal import Decimal


from . import services
from .models import DrawerSession, Payment, PaymentMethod, Refund
from .serializers import (
    CloseDrawerSerializer, DrawerSerializer, OpenDrawerSerializer, PaymentSerializer,
    RecordPaymentSerializer, RefundSerializer, IssueRefundSerializer,
)


class DrawerViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    serializer_class = DrawerSerializer
    pagination_class = StandardPagination

    def get_permissions(self):
        if self.action == "list":
            return [requires("payment.view")()]
        return [requires("payment.take")()]

    def get_queryset(self):
        queryset = scoped(
            DrawerSession.objects.select_related("branch", "cashier"),
            self.request.user, "payment.view",
        )
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        return queryset.order_by("-id")

    def _present(self, request, drawer, http_status=status.HTTP_200_OK):
        return Response(DrawerSerializer(drawer, context={"request": request}).data, status=http_status)

    def create(self, request):
        serializer = OpenDrawerSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            drawer = services.open_drawer(
                branch=data["branch"], cashier=request.user,
                opening_float=data["opening_float"], notes=data["notes"],
            )
        return self._present(request, drawer, status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"], url_path="current")
    def current(self, request):
        drawer = (
            DrawerSession.objects.select_related("branch", "cashier")
            .filter(cashier=request.user, closed_at__isnull=True)
            .first()
        )
        if drawer is None:
            raise NotFound("You have no open drawer.")
        return self._present(request, drawer)

    @action(detail=True, methods=["post"], url_path="close")
    def close(self, request, public_id=None):
        # Only the cashier who opened a drawer can close it. (Managers closing a
        # drawer for someone who has left is a later, audited feature.)
        drawer = get_object_or_404(
            DrawerSession.objects.select_related("branch", "cashier"),
            public_id=public_id, cashier=request.user,
        )
        serializer = CloseDrawerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            closed = services.close_drawer(
                drawer=drawer, counted_cash=data["counted_cash"], actor=request.user, notes=data["notes"]
            )
        return self._present(request, closed)


class PaymentViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = PaymentSerializer
    permission_classes = [requires("payment.view")]
    pagination_class = LedgerCursorPagination

    def get_queryset(self):
        queryset = scoped(
            Payment.objects.select_related("order", "branch", "received_by"),
            self.request.user, "payment.view",
        )
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        order = uuid_param(self.request, "order")
        if order:
            queryset = queryset.filter(order__public_id=order)
        method = self.request.query_params.get("method")
        if method:
            if method not in PaymentMethod.values:
                raise serializers.ValidationError(
                    {"method": "Unknown payment method."})
            queryset = queryset.filter(method=method)
        return queryset


def _order_block(order):
    return {
        "public_id": str(order.public_id),
        "number": order.number,
        "status": order.status,
        "payment_status": order.payment_status,
        "total": str(order.total),
        "amount_paid": str(order.amount_paid),
        "amount_refunded": str(order.amount_refunded),
        "balance_due": str(quantize_money(max(order.total - order.net_paid, Decimal(0)))),
        "refund_due": str(quantize_money(order.refund_due)),
    }


class OrderPaymentView(APIView):
    permission_classes = [requires("payment.take")]

    def post(self, request, public_id):
        # An order at a branch you cannot take payments for does not exist for you.
        order = django_get_object_or_404(
            Order.objects.select_related("branch__organization"),
            public_id=public_id, branch__in=branches_for(
                request.user, "payment.take"),
        )
        serializer = RecordPaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            payment, created = services.record_payment(
                order=order, method=data["method"], amount=data["amount"], actor=request.user,
                tendered=data.get("tendered"), reference=data["reference"],
                client_ref=data.get("client_ref"),
            )
        # fresh: payment may have released it to the kitchen
        order = Order.objects.get(pk=order.pk)
        return Response(
            {
                "payment": PaymentSerializer(payment, context={"request": request}).data,
                "order": _order_block(order)
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class OrderRefundView(APIView):
    permission_classes = [requires("void.approve")]

    def post(self, request, public_id):
        order = django_get_object_or_404(
            Order.objects.select_related("branch__organization"),
            public_id=public_id, branch__in=branches_for(
                request.user, "void.approve"),
        )
        serializer = IssueRefundSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            refund, created = services.issue_refund(
                order=order, method=data["method"], amount=data["amount"], reason=data["reason"],
                actor=request.user, reference=data["reference"], client_ref=data.get(
                    "client_ref"),
            )
        order = Order.objects.get(pk=order.pk)
        return Response(
            {"refund": RefundSerializer(
                refund).data, "order": _order_block(order)},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class RefundViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = RefundSerializer
    permission_classes = [requires("payment.view")]
    pagination_class = LedgerCursorPagination

    def get_queryset(self):
        queryset = scoped(
            Refund.objects.select_related("order", "branch", "issued_by"),
            self.request.user, "payment.view",
        )
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        order = uuid_param(self.request, "order")
        if order:
            queryset = queryset.filter(order__public_id=order)
        return queryset
