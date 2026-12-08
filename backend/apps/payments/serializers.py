from decimal import Decimal

from rest_framework import serializers

from apps.accounts.authz import branch_ids_for, branches_for
from apps.core.money import quantize_money
from apps.tenancy.models import Branch
from decimal import Decimal
from .models import DrawerSession, Payment, PaymentMethod, Refund


from .models import DrawerSession, Payment, PaymentMethod


class PaymentSerializer(serializers.ModelSerializer):
    order = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    order_number = serializers.IntegerField(
        source="order.number", read_only=True)
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    received_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    change_due = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = [
            "public_id", "order", "order_number", "branch", "business_date", "method",
            "amount", "tendered", "change_due", "reference", "received_by", "created_at",
        ]

    def get_change_due(self, obj):
        return str(quantize_money(obj.tendered - obj.amount))


class DrawerSerializer(serializers.ModelSerializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    cashier = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    opened_at = serializers.DateTimeField(source="created_at", read_only=True)
    status = serializers.CharField(read_only=True)

    class Meta:
        model = DrawerSession
        fields = [
            "public_id", "branch", "cashier", "opened_at", "opening_float", "closed_at",
            "counted_cash", "expected_cash", "variance", "status", "notes",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # Blind count: the expected total and the variance are for reviewers only.
        if instance.branch_id not in self._reviewer_branch_ids():
            data.pop("expected_cash", None)
            data.pop("variance", None)
        return data

    def _reviewer_branch_ids(self):
        context = self.context
        if "payment_view_branch_ids" not in context:
            context["payment_view_branch_ids"] = branch_ids_for(
                context["request"].user, "payment.view"
            )
        return context["payment_view_branch_ids"]


class OpenDrawerSerializer(serializers.Serializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    opening_float = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0"), default=Decimal("0")
    )
    notes = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = branches_for(
            self.context["request"].user, "payment.take")


class CloseDrawerSerializer(serializers.Serializer):
    counted_cash = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0")
    )
    notes = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")


class RecordPaymentSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=PaymentMethod.values)
    amount = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.01")
    )
    tendered = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.01"), required=False
    )
    reference = serializers.CharField(
        max_length=64, required=False, allow_blank=True, default="")
    client_ref = serializers.UUIDField(required=False)


class RefundSerializer(serializers.ModelSerializer):
    order = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    order_number = serializers.IntegerField(
        source="order.number", read_only=True)
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    issued_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)

    class Meta:
        model = Refund
        fields = [
            "public_id", "order", "order_number", "branch", "business_date", "method",
            "amount", "reason", "reference", "issued_by", "created_at",
        ]


class IssueRefundSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=PaymentMethod.values)
    amount = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    reason = serializers.CharField(max_length=255)
    reference = serializers.CharField(
        max_length=64, required=False, allow_blank=True, default="")
    client_ref = serializers.UUIDField(required=False)
