from rest_framework import serializers

from apps.accounts.authz import branches_for
from apps.catalog.models import MenuItem
from apps.tenancy.models import Branch
from apps.core.money import quantize_money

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

    class Meta:
        model = OrderLine
        fields = ["public_id", "menu_item", "item_name",
                  "quantity", "unit_price", "notes"]
        # Cost fields are deliberately absent: waiters and chefs must not see what
        # a dish costs. Costs reach managers through the analytics endpoints later.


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

    def get_balance_due(self, obj):
        # a string, never a float
        return str(quantize_money(obj.total - obj.amount_paid))

    class Meta:
        model = Order
        fields = [
            "public_id", "branch", "table", "table_label", "channel", "status", "number",
            "business_date", "notes", "subtotal", "tax", "total", "payment_status", "amount_paid", "balance_due", "created_by", "waiter",
            "sent_at", "cancelled_reason", "created_at",
        ]


class OrderDetailSerializer(OrderSerializer):
    lines = OrderLineSerializer(many=True, read_only=True)
    events = OrderEventSerializer(many=True, read_only=True)

    class Meta(OrderSerializer.Meta):
        fields = OrderSerializer.Meta.fields + ["lines", "events"]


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
