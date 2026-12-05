from decimal import Decimal

from rest_framework import serializers

from apps.accounts.authz import branch_ids_for, branches_for
from apps.inventory.models import Ingredient
from apps.inventory.units import UNITS
from apps.tenancy.models import Branch

from .models import WasteReason, WasteRecord


class WasteRecordSerializer(serializers.ModelSerializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient_name = serializers.CharField(
        source="ingredient.name", read_only=True)
    base_unit = serializers.CharField(
        source="ingredient.base_unit", read_only=True)
    recorded_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    reviewed_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)

    class Meta:
        model = WasteRecord
        fields = [
            "public_id", "branch", "ingredient", "ingredient_name", "base_unit", "quantity",
            "reason", "note", "unit_cost", "cost_total", "cost_known", "business_date",
            "recorded_by", "needs_review", "reviewed_by", "reviewed_at", "review_note", "created_at",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        context = self.context
        if "cost_branch_ids" not in context:
            context["cost_branch_ids"] = branch_ids_for(
                context["request"].user, "cost.view")
        if instance.branch_id not in context["cost_branch_ids"]:
            for key in ("unit_cost", "cost_total", "cost_known"):
                # the person who threw it away need not know what it cost
                data.pop(key, None)
        return data


class RecordWasteSerializer(serializers.Serializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Ingredient.objects.none()
    )
    quantity = serializers.DecimalField(
        max_digits=18, decimal_places=6, min_value=Decimal("0.000001")
    )
    unit = serializers.ChoiceField(choices=list(UNITS), required=False)
    reason = serializers.ChoiceField(choices=WasteReason.values)
    note = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default="")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = self.context["request"].user
        self.fields["branch"].queryset = branches_for(user, "waste.record")
        self.fields["ingredient"].queryset = Ingredient.objects.filter(
            organization_id=user.organization_id, is_active=True
        )


class ReviewWasteSerializer(serializers.Serializer):
    note = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")
