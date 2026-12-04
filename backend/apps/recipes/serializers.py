from decimal import Decimal

from rest_framework import serializers

from apps.core.money import quantize_qty
from apps.inventory.models import Ingredient
from apps.inventory.units import UNITS

from .models import Recipe, RecipeLine


class RecipeLineInputSerializer(serializers.Serializer):
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Ingredient.objects.none()
    )
    quantity = serializers.DecimalField(
        max_digits=18, decimal_places=6, min_value=Decimal("0.000001")
    )
    unit = serializers.ChoiceField(choices=list(UNITS), required=False)
    waste_pct = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"),
        max_value=Decimal("99.99"), default=Decimal("0"),
    )


class RecipeInputSerializer(serializers.Serializer):
    yield_portions = serializers.DecimalField(
        max_digits=8, decimal_places=3, min_value=Decimal("0.001"), default=Decimal("1")
    )
    notes = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")
    lines = RecipeLineInputSerializer(
        many=True, allow_empty=False, max_length=100)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = self.context["request"].user
        # A client may only name ingredients of its own organization; others fail
        # exactly like ids that do not exist.
        self.fields["lines"].child.fields["ingredient"].queryset = Ingredient.objects.filter(
            organization_id=user.organization_id, is_active=True
        )

    def validate_lines(self, lines):
        ids = [line["ingredient"].pk for line in lines]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError(
                "Each ingredient may appear only once; combine the amounts."
            )
        return lines


class RecipeLineSerializer(serializers.ModelSerializer):
    ingredient = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    ingredient_name = serializers.CharField(
        source="ingredient.name", read_only=True)
    base_unit = serializers.CharField(
        source="ingredient.base_unit", read_only=True)

    class Meta:
        model = RecipeLine
        fields = ["ingredient", "ingredient_name",
                  "base_unit", "quantity", "waste_pct"]


class RecipeSerializer(serializers.ModelSerializer):
    created_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    lines = RecipeLineSerializer(many=True, read_only=True)

    class Meta:
        model = Recipe
        fields = ["public_id", "version", "yield_portions",
                  "notes", "created_by", "created_at", "lines"]


def costing_payload(economics, branch):
    """Plain dict for the costing block. Money is always a string, never a float."""
    cost = economics.cost
    return {
        "branch": str(branch.public_id),
        "recipe_version": cost.version,
        "complete": cost.complete,
        "missing_costs": cost.missing,
        "cost_per_portion": str(cost.cost),
        "price": str(economics.price),
        "net_price": str(economics.net_price),
        "margin": str(economics.margin),
        "margin_pct": None if economics.margin_pct is None else str(economics.margin_pct),
        "food_cost_pct": None if economics.food_cost_pct is None else str(economics.food_cost_pct),
        "lines": [
            {
                "ingredient": str(line.ingredient.public_id),
                "ingredient_name": line.ingredient.name,
                "quantity": str(quantize_qty(line.quantity)),
                "unit_cost": str(line.unit_cost),
                "cost": str(line.cost.quantize(Decimal("0.000001"))),
            }
            for line in cost.lines
        ],
    }
