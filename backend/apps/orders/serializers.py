from rest_framework import serializers

from apps.accounts.authz import branches_for
from apps.catalog.models import MenuItem
from apps.tenancy.models import Branch
from apps.core.money import quantize_money
from .models import VoidRequest, VoidDisposition, VoidStatus
from decimal import Decimal

from .models import Order, OrderEvent, OrderLine, Table


class TableSerializer(serializers.ModelSerializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)

    class Meta:
        model = Table
        fields = ["public_id", "branch", "label", "seats"]


class OrderLineSerializer(serializers.ModelSerializer):
    menu_item = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    is_voided = serializers.BooleanField(read_only=True)

    class Meta:
        model = OrderLine
        fields = ["public_id", "menu_item", "item_name", "quantity",
                  "unit_price", "notes", "is_voided", "voided_at"]


class VoidRequestSerializer(serializers.ModelSerializer):
    order = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    order_number = serializers.IntegerField(
        source="order.number", read_only=True)
    line = serializers.SlugRelatedField(slug_field="public_id", read_only=True)
    item_name = serializers.CharField(source="line.item_name", read_only=True)
    quantity = serializers.IntegerField(source="line.quantity", read_only=True)
    requested_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    decided_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)

    class Meta:
        model = VoidRequest
        fields = [
            "public_id", "order", "order_number", "line", "item_name", "quantity", "reason",
            "status", "disposition", "requested_by", "decided_by", "decided_at",
            "decision_note", "created_at",
        ]


class OrderEventSerializer(serializers.ModelSerializer):
    actor = serializers.SlugRelatedField(slug_field="username", read_only=True)

    class Meta:
        model = OrderEvent
        fields = ["event_type", "from_status",
                  "to_status", "message", "actor", "created_at"]


class OrderSerializer(serializers.ModelSerializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    table = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    table_label = serializers.CharField(
        source="table.label", read_only=True, default=None)
    created_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    waiter = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    balance_due = serializers.SerializerMethodField()
    refund_due = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "public_id", "branch", "table", "table_label", "channel", "status", "number",
            "business_date", "notes", "subtotal", "tax", "total", "payment_status",
            "amount_paid", "amount_refunded", "balance_due", "refund_due", "created_by",
            "waiter", "sent_at", "cancelled_reason", "created_at",
        ]

    def get_balance_due(self, obj):
        return str(quantize_money(max(obj.total - obj.net_paid, Decimal(0))))

    def get_refund_due(self, obj):
        return str(quantize_money(obj.refund_due))


class OrderDetailSerializer(OrderSerializer):
    lines = OrderLineSerializer(many=True, read_only=True)
    events = OrderEventSerializer(many=True, read_only=True)
    void_requests = VoidRequestSerializer(many=True, read_only=True)

    class Meta(OrderSerializer.Meta):
        fields = OrderSerializer.Meta.fields + \
            ["lines", "events", "void_requests"]


class OpenOrderSerializer(serializers.Serializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    channel = serializers.ChoiceField(choices=["waiter", "takeaway"])
    table = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Table.objects.none(), required=False, allow_null=True
    )
    notes = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")
    client_ref = serializers.UUIDField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        branches = branches_for(self.context["request"].user, "order.create")
        self.fields["branch"].queryset = branches
        self.fields["table"].queryset = Table.objects.filter(
            branch__in=branches, is_active=True)


class AddLineSerializer(serializers.Serializer):
    menu_item = serializers.SlugRelatedField(
        slug_field="public_id", queryset=MenuItem.objects.none()
    )
    quantity = serializers.IntegerField(min_value=1, max_value=100)
    notes = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["menu_item"].queryset = MenuItem.objects.filter(
            organization_id=self.context["request"].user.organization_id, is_active=True
        )


class CancelSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class RequestVoidSerializer(serializers.Serializer):
    line = serializers.UUIDField()
    reason = serializers.CharField(max_length=255)


class DecideVoidSerializer(serializers.Serializer):
    disposition = serializers.ChoiceField(choices=VoidDisposition.values)
    note = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")


class RejectVoidSerializer(serializers.Serializer):
    note = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")
