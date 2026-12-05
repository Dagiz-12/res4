from decimal import Decimal

from rest_framework import serializers

from apps.accounts.authz import branch_ids_for, branches_for
from apps.core.money import quantize_money
from apps.tenancy.models import Branch

from .models import BranchStock, Ingredient, StockMovement, StockCount, StockCountLine
from .units import UNITS
from apps.core.money import quantize_money, quantize_qty


class CostHidingMixin:
    """Remove cost fields for branches where the user lacks `cost.view`.

    Seeing quantities and seeing what you PAID are different rights: a
    storekeeper counts flour but should not learn supplier prices.
    """

    cost_fields = ()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.branch_id not in self._cost_branch_ids():
            for field in self.cost_fields:
                data.pop(field, None)
        return data

    def _cost_branch_ids(self):
        context = self.context  # shared by every row of a list, so computed once
        if "cost_branch_ids" not in context:
            context["cost_branch_ids"] = branch_ids_for(
                context["request"].user, "cost.view")
        return context["cost_branch_ids"]


class IngredientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Ingredient
        fields = ["public_id", "name", "category", "base_unit", "is_active"]
        read_only_fields = ["public_id"]

    def validate_name(self, value):
        value = value.strip()
        organization = self.context["request"].user.organization
        duplicates = Ingredient.objects.filter(
            organization=organization, name__iexact=value)
        if self.instance:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise serializers.ValidationError(
                "An ingredient with this name already exists.")
        return value

    def validate_base_unit(self, value):
        if self.instance and value != self.instance.base_unit and self.instance.movements.exists():
            # Existing movements are stored in the old unit; reinterpreting them
            # would silently corrupt every quantity and cost.
            raise serializers.ValidationError(
                "The base unit cannot change once stock movements exist."
            )
        return value


class BranchStockSerializer(CostHidingMixin, serializers.ModelSerializer):
    cost_fields = ("avg_cost", "stock_value")

    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient_name = serializers.CharField(
        source="ingredient.name", read_only=True)
    base_unit = serializers.CharField(
        source="ingredient.base_unit", read_only=True)
    below_reorder = serializers.SerializerMethodField()
    stock_value = serializers.SerializerMethodField()

    class Meta:
        model = BranchStock
        fields = [
            "branch", "ingredient", "ingredient_name", "base_unit", "quantity",
            "reorder_level", "below_reorder", "avg_cost", "stock_value",
        ]

    def get_below_reorder(self, obj):
        return obj.reorder_level > 0 and obj.quantity <= obj.reorder_level

    def get_stock_value(self, obj):
        # Return a string: a raw Decimal from a method field is encoded as a
        # float, and floats must never carry money.
        return str(quantize_money(obj.quantity * obj.avg_cost))


class MovementSerializer(CostHidingMixin, serializers.ModelSerializer):
    cost_fields = ("unit_cost", "avg_cost_after")

    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient_name = serializers.CharField(
        source="ingredient.name", read_only=True)
    created_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)

    class Meta:
        model = StockMovement
        fields = [
            "public_id", "branch", "ingredient", "ingredient_name", "movement_type",
            "quantity_delta", "balance_after", "unit_cost", "avg_cost_after",
            "reason", "reference_type", "reference_id", "created_by", "created_at",
        ]
        read_only_fields = fields


class ReceiveStockSerializer(serializers.Serializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Ingredient.objects.none()
    )
    quantity = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0.001")
    )
    unit = serializers.ChoiceField(choices=list(UNITS), required=False)
    unit_cost = serializers.DecimalField(
        max_digits=16, decimal_places=6, min_value=Decimal("0"))
    reference = serializers.CharField(
        max_length=64, required=False, allow_blank=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = self.context["request"].user
        # The choices a client may name are limited to what THEY may use. Another
        # branch's id then fails exactly like a non-existent one, so errors can't
        # be used to discover ids that belong to somebody else.
        self.fields["branch"].queryset = branches_for(user, "stock.receive")
        self.fields["ingredient"].queryset = Ingredient.objects.filter(
            organization_id=user.organization_id, is_active=True
        )


def _reviewer_branch_ids(serializer):
    context = serializer.context
    if "count_reviewer_branch_ids" not in context:
        context["count_reviewer_branch_ids"] = branch_ids_for(
            context["request"].user, "waste.approve"
        )
    return context["count_reviewer_branch_ids"]


class StockCountLineSerializer(serializers.ModelSerializer):
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient_name = serializers.CharField(
        source="ingredient.name", read_only=True)
    base_unit = serializers.CharField(
        source="ingredient.base_unit", read_only=True)
    counted_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    variance = serializers.SerializerMethodField()

    class Meta:
        model = StockCountLine
        fields = [
            "ingredient", "ingredient_name", "base_unit", "counted_quantity",
            "expected_quantity", "variance", "times_counted", "counted_by", "counted_at",
        ]

    def get_variance(self, obj):
        return str(quantize_qty(obj.variance))

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # Blind count: counters never see what the system expected.
        if instance.count.branch_id not in _reviewer_branch_ids(self):
            data.pop("expected_quantity", None)
            data.pop("variance", None)
        return data


class StockCountSerializer(serializers.ModelSerializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    started_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    posted_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    lines_counted = serializers.SerializerMethodField()

    class Meta:
        model = StockCount
        fields = [
            "public_id", "branch", "status", "notes", "started_by", "created_at",
            "posted_by", "posted_at", "lines_counted",
        ]

    def get_lines_counted(self, obj):
        annotated = getattr(obj, "lines_counted", None)
        return obj.lines.count() if annotated is None else annotated


class StockCountDetailSerializer(StockCountSerializer):
    lines = StockCountLineSerializer(many=True, read_only=True)

    class Meta(StockCountSerializer.Meta):
        fields = StockCountSerializer.Meta.fields + ["lines"]


class StartCountSerializer(serializers.Serializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    notes = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = branches_for(
            self.context["request"].user, "stock.count"
        )


class CountLineInputSerializer(serializers.Serializer):
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Ingredient.objects.none()
    )
    quantity = serializers.DecimalField(
        max_digits=18, decimal_places=6, min_value=Decimal("0"))
    unit = serializers.ChoiceField(choices=list(UNITS), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ingredient"].queryset = Ingredient.objects.filter(
            organization_id=self.context["request"].user.organization_id, is_active=True
        )
