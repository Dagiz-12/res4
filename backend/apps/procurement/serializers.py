from decimal import Decimal

from rest_framework import serializers

from apps.accounts.authz import branches_for
from apps.core.money import quantize_cost, quantize_money, quantize_qty
from apps.inventory.models import Ingredient
from apps.inventory.units import UNITS
from apps.tenancy.models import Branch

from .models import (
    GoodsReceipt, GoodsReceiptLine, PurchaseOrder, PurchaseOrderLine, Supplier, SupplierItem,
    SupplierPrice,
)

PRICE = dict(max_digits=14, decimal_places=2, min_value=Decimal("0"))


# ---------- suppliers, items, prices ----------

class SupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = Supplier
        fields = [
            "public_id", "name", "contact_name", "phone", "email", "address",
            "payment_terms", "notes", "is_active",
        ]
        read_only_fields = ["public_id"]

    def validate_name(self, value):
        value = value.strip()
        duplicates = Supplier.objects.filter(
            organization=self.context["request"].user.organization, name__iexact=value
        )
        if self.instance:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise serializers.ValidationError(
                "A supplier with this name already exists.")
        return value


class SupplierItemSerializer(serializers.ModelSerializer):
    supplier = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    supplier_name = serializers.CharField(
        source="supplier.name", read_only=True)
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient_name = serializers.CharField(
        source="ingredient.name", read_only=True)
    base_unit = serializers.CharField(
        source="ingredient.base_unit", read_only=True)
    base_units_per_pack = serializers.SerializerMethodField()
    current_price = serializers.SerializerMethodField()
    cost_per_base_unit = serializers.SerializerMethodField()

    class Meta:
        model = SupplierItem
        fields = [
            "public_id", "supplier", "supplier_name", "ingredient", "ingredient_name", "base_unit",
            "description", "pack_quantity", "pack_unit", "base_units_per_pack", "current_price",
            "cost_per_base_unit", "is_active",
        ]

    # `latest_price` is annotated by the view's queryset: one query for the whole page.
    def get_base_units_per_pack(self, obj):
        return str(quantize_qty(obj.base_units_per_pack))

    def get_current_price(self, obj):
        price = getattr(obj, "latest_price", None)
        return None if price is None else str(quantize_money(price))

    def get_cost_per_base_unit(self, obj):
        price = getattr(obj, "latest_price", None)
        return None if price is None else str(quantize_cost(price / obj.base_units_per_pack))


class SupplierPriceSerializer(serializers.ModelSerializer):
    recorded_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    change_pct = serializers.SerializerMethodField()

    class Meta:
        model = SupplierPrice
        fields = ["public_id", "price", "source", "note",
                  "recorded_by", "created_at", "change_pct"]

    def get_change_pct(self, obj):
        # set by the view from the previous row
        value = getattr(obj, "change_pct", None)
        return None if value is None else str(value)


class SupplierItemInputSerializer(serializers.Serializer):
    supplier = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Supplier.objects.none())
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Ingredient.objects.none())
    pack_quantity = serializers.DecimalField(
        max_digits=18, decimal_places=6, min_value=Decimal("0.000001")
    )
    pack_unit = serializers.ChoiceField(choices=list(UNITS))
    price = serializers.DecimalField(**PRICE)
    description = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default="")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        organization_id = self.context["request"].user.organization_id
        self.fields["supplier"].queryset = Supplier.objects.filter(
            organization_id=organization_id, is_active=True
        )
        self.fields["ingredient"].queryset = Ingredient.objects.filter(
            organization_id=organization_id, is_active=True
        )


class SetPriceSerializer(serializers.Serializer):
    price = serializers.DecimalField(**PRICE)
    note = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


# ---------- purchase orders ----------

class PurchaseOrderLineSerializer(serializers.ModelSerializer):
    supplier_item = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient_name = serializers.CharField(
        source="supplier_item.ingredient.name", read_only=True)
    pack_quantity = serializers.DecimalField(
        source="supplier_item.pack_quantity", max_digits=14, decimal_places=3, read_only=True
    )
    pack_unit = serializers.CharField(
        source="supplier_item.pack_unit", read_only=True)
    line_total = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseOrderLine
        fields = [
            "supplier_item", "ingredient_name", "pack_quantity", "pack_unit",
            "packs_ordered", "packs_received", "unit_price", "line_total",
        ]

    def get_line_total(self, obj):
        return str(quantize_money(obj.packs_ordered * obj.unit_price))


class PurchaseOrderSerializer(serializers.ModelSerializer):
    reference = serializers.CharField(read_only=True)
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    supplier = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    supplier_name = serializers.CharField(
        source="supplier.name", read_only=True)
    created_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    ordered_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    total = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseOrder
        fields = [
            "public_id", "reference", "branch", "supplier", "supplier_name", "status",
            "expected_at", "notes", "total", "created_by", "ordered_by", "ordered_at",
            "closed_reason", "created_at",
        ]

    def get_total(self, obj):
        return str(quantize_money(getattr(obj, "order_total", None) or Decimal(0)))


class PurchaseOrderDetailSerializer(PurchaseOrderSerializer):
    lines = PurchaseOrderLineSerializer(many=True, read_only=True)
    receipts = serializers.SerializerMethodField()

    class Meta(PurchaseOrderSerializer.Meta):
        fields = PurchaseOrderSerializer.Meta.fields + ["lines", "receipts"]

    def get_receipts(self, obj):
        return [
            {"public_id": str(
                r.public_id), "invoice_number": r.invoice_number, "business_date": r.business_date}
            for r in obj.receipts.all()
        ]


class POLineInputSerializer(serializers.Serializer):
    supplier_item = serializers.SlugRelatedField(
        slug_field="public_id", queryset=SupplierItem.objects.none()
    )
    packs = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0.001"))


def _sellable_items(user):
    return SupplierItem.objects.filter(
        supplier__organization_id=user.organization_id, is_active=True
    ).select_related("supplier", "ingredient")


class CreatePurchaseOrderSerializer(serializers.Serializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    supplier = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Supplier.objects.none())
    expected_at = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")
    lines = POLineInputSerializer(many=True, allow_empty=False, max_length=100)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = self.context["request"].user
        self.fields["branch"].queryset = branches_for(user, "purchase.draft")
        self.fields["supplier"].queryset = Supplier.objects.filter(
            organization_id=user.organization_id, is_active=True
        )
        self.fields["lines"].child.fields["supplier_item"].queryset = _sellable_items(
            user)


# ---------- goods receipts ----------

class GoodsReceiptLineSerializer(serializers.ModelSerializer):
    supplier_item = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient_name = serializers.CharField(
        source="supplier_item.ingredient.name", read_only=True)
    line_total = serializers.SerializerMethodField()

    class Meta:
        model = GoodsReceiptLine
        fields = ["supplier_item", "ingredient_name", "packs",
                  "unit_price", "ordered_unit_price", "line_total"]

    def get_line_total(self, obj):
        return str(quantize_money(obj.packs * obj.unit_price))


class GoodsReceiptSerializer(serializers.ModelSerializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    supplier = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    supplier_name = serializers.CharField(
        source="supplier.name", read_only=True)
    purchase_order = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    purchase_order_reference = serializers.SerializerMethodField()
    received_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)

    class Meta:
        model = GoodsReceipt
        fields = [
            "public_id", "branch", "supplier", "supplier_name", "purchase_order",
            "purchase_order_reference", "invoice_number", "notes", "business_date",
            "received_by", "created_at",
        ]

    def get_purchase_order_reference(self, obj):
        return obj.purchase_order.reference if obj.purchase_order_id else None


class GoodsReceiptDetailSerializer(GoodsReceiptSerializer):
    lines = GoodsReceiptLineSerializer(many=True, read_only=True)

    class Meta(GoodsReceiptSerializer.Meta):
        fields = GoodsReceiptSerializer.Meta.fields + ["lines"]


class ReceiptLineInputSerializer(serializers.Serializer):
    supplier_item = serializers.SlugRelatedField(
        slug_field="public_id", queryset=SupplierItem.objects.none()
    )
    packs = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0.001"))
    # what the invoice charged per pack
    unit_price = serializers.DecimalField(**PRICE)


class ReceiveGoodsSerializer(serializers.Serializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    supplier = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Supplier.objects.none())
    purchase_order = serializers.SlugRelatedField(
        slug_field="public_id", queryset=PurchaseOrder.objects.none(), required=False, allow_null=True
    )
    invoice_number = serializers.CharField(
        max_length=60, required=False, allow_blank=True, default="")
    notes = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")
    client_ref = serializers.UUIDField(required=False)
    lines = ReceiptLineInputSerializer(
        many=True, allow_empty=False, max_length=100)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = self.context["request"].user
        branches = branches_for(user, "stock.receive")
        self.fields["branch"].queryset = branches
        self.fields["supplier"].queryset = Supplier.objects.filter(
            organization_id=user.organization_id, is_active=True
        )
        self.fields["purchase_order"].queryset = PurchaseOrder.objects.filter(
            branch__in=branches)
        self.fields["lines"].child.fields["supplier_item"].queryset = _sellable_items(
            user)
