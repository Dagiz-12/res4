import uuid

from django.db.models import Prefetch
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.generics import ListAPIView
from rest_framework.response import Response

from apps.accounts.authz import branches_for, can, holds_anywhere
from apps.accounts.permissions import requires
from apps.accounts.scoping import scoped
from apps.core.api import domain_errors, uuid_param
from apps.core.pagination import StandardPagination


from . import services
from .models import Order, OrderEvent, OrderLine, OrderStatus, Table, VoidRequest, VoidStatus
from .serializers import (
    AddLineSerializer, CancelSerializer, OpenOrderSerializer, OrderDetailSerializer,
    OrderSerializer, TableSerializer, DecideVoidSerializer, RejectVoidSerializer, RequestVoidSerializer, VoidRequestSerializer
)


def _load(pk):
    """One order with everything the detail view needs, in a fixed number of queries."""
    return (
        Order.objects.select_related("branch", "table", "created_by", "waiter")
        .prefetch_related(
            Prefetch("lines", queryset=OrderLine.objects.order_by("id")),
            Prefetch("events", queryset=OrderEvent.objects.select_related(
                "actor").order_by("id")),
            Prefetch(
                "void_requests",
                queryset=VoidRequest.objects.select_related(
                    "order", "line", "requested_by", "decided_by"
                ).order_by("id"),
            ),
        )
        .get(pk=pk)
    )


class OrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    pagination_class = StandardPagination
    permission_classes = [requires("order.view")]

    def get_queryset(self):
        # Visibility first: an order outside the user's branches simply does not exist for them.
        queryset = scoped(
            Order.objects.select_related(
                "branch", "table", "created_by", "waiter"),
            self.request.user, "order.view",
        )
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            if status_filter not in OrderStatus.values:
                raise ValidationError({"status": "Unknown status."})
            queryset = queryset.filter(status=status_filter)
        return queryset.order_by("-id")

    def get_serializer_class(self):
        return OrderDetailSerializer if self.action == "retrieve" else OrderSerializer

    def _require(self, request, order, codename):
        # The user can SEE this order (it came from the scoped queryset), so a missing
        # right is an honest 403 rather than a 404.
        if not can(request.user, codename, order.branch):
            raise PermissionDenied()

    def _detail(self, order, http_status=status.HTTP_200_OK):
        return Response(OrderDetailSerializer(_load(order.pk)).data, status=http_status)

    def retrieve(self, request, *args, **kwargs):
        # get_object() enforces visibility (an order you cannot see is a 404);
        # _load() then fetches lines, events and void requests with a fixed
        # ORDER BY and without one query per row.
        return self._detail(self.get_object())

    def create(self, request):
        if not holds_anywhere(request.user, "order.create"):
            raise PermissionDenied()
        serializer = OpenOrderSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            order, created = services.open_order(
                branch=data["branch"], actor=request.user, channel=data["channel"],
                table=data.get("table"), notes=data["notes"], client_ref=data.get("client_ref"),
            )
        return self._detail(order, status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="lines")
    def add_line(self, request, public_id=None):
        order = self.get_object()
        self._require(request, order, "order.create")
        serializer = AddLineSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            services.add_line(
                order=order, menu_item=data["menu_item"], quantity=data["quantity"],
                notes=data["notes"], actor=request.user,
            )
        return self._detail(order, status.HTTP_201_CREATED)

    @action(detail=True, methods=["delete"], url_path=r"lines/(?P<line_id>[^/.]+)")
    def remove_line(self, request, public_id=None, line_id=None):
        order = self.get_object()
        self._require(request, order, "order.create")
        try:
            line = order.lines.get(public_id=uuid.UUID(line_id))
        except (ValueError, OrderLine.DoesNotExist):
            raise NotFound()
        with domain_errors():
            services.remove_line(order=order, line=line, actor=request.user)
        return self._detail(order)

    @action(detail=True, methods=["post"], url_path="send")
    def send(self, request, public_id=None):
        order = self.get_object()
        self._require(request, order, "order.create")
        with domain_errors():
            services.send_to_kitchen(order=order, actor=request.user)
        return self._detail(order)

    @action(detail=True, methods=["post"], url_path="ready")
    def ready(self, request, public_id=None):
        order = self.get_object()
        self._require(request, order, "kitchen.update")
        with domain_errors():
            services.mark_ready(order=order, actor=request.user)
        return self._detail(order)

    @action(detail=True, methods=["post"], url_path="serve")
    def serve(self, request, public_id=None):
        order = self.get_object()
        self._require(request, order, "order.create")
        with domain_errors():
            services.mark_served(order=order, actor=request.user)
        return self._detail(order)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, public_id=None):
        order = self.get_object()
        # Dropping a draft is routine; cancelling food already sent to the kitchen
        # costs money, so it needs the void-approval right.
        self._require(
            request, order,
            "order.create" if order.status in (
                OrderStatus.DRAFT, OrderStatus.AWAITING_PAYMENT) else "void.approve",
        )
        serializer = CancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            services.cancel_order(
                order=order, reason=serializer.validated_data["reason"], actor=request.user)
        return self._detail(order)

    @action(detail=True, methods=["post"], url_path="void-requests")
    def void_requests(self, request, public_id=None):
        order = self.get_object()
        if not (
            can(request.user, "void.request", order.branch)
            or can(request.user, "void.approve", order.branch)
        ):
            raise PermissionDenied()
        serializer = RequestVoidSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            line = order.lines.get(public_id=serializer.validated_data["line"])
        except OrderLine.DoesNotExist:
            raise NotFound()
        with domain_errors():
            services.request_void(
                order=order, line=line, reason=serializer.validated_data["reason"], actor=request.user
            )
        return self._detail(order, status.HTTP_201_CREATED)


class TableListView(ListAPIView):
    serializer_class = TableSerializer
    permission_classes = [requires("order.view")]
    pagination_class = StandardPagination

    def get_queryset(self):
        return (
            Table.objects.filter(
                branch__in=branches_for(self.request.user, "order.view"), is_active=True
            )
            .select_related("branch")
            .order_by("branch__name", "label")
        )


class VoidRequestViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    serializer_class = VoidRequestSerializer
    permission_classes = [requires("void.approve")]
    pagination_class = StandardPagination

    def get_queryset(self):
        queryset = scoped(
            VoidRequest.objects.select_related(
                "order", "line", "requested_by", "decided_by"),
            self.request.user, "void.approve", branch_field="order__branch",
        )
        status_filter = self.request.query_params.get("status")
        if status_filter:
            if status_filter not in VoidStatus.values:
                raise ValidationError({"status": "Unknown status."})
            queryset = queryset.filter(status=status_filter)
        return queryset.order_by("-id")

    @action(detail=True, methods=["post"], url_path="approve")
    def approve(self, request, public_id=None):
        void_request = self.get_object()
        serializer = DecideVoidSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            decided = services.approve_void(
                request=void_request, disposition=serializer.validated_data["disposition"],
                note=serializer.validated_data["note"], actor=request.user,
            )
        return Response(VoidRequestSerializer(decided).data)

    @action(detail=True, methods=["post"], url_path="reject")
    def reject(self, request, public_id=None):
        void_request = self.get_object()
        serializer = RejectVoidSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            decided = services.reject_void(
                request=void_request, note=serializer.validated_data["note"], actor=request.user
            )
        return Response(VoidRequestSerializer(decided).data)
