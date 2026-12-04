from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max

from apps.catalog.models import MenuItem
from apps.core.money import quantize_qty
from apps.inventory.units import factor

from .models import Recipe, RecipeLine

TWO_PLACES = Decimal("0.01")
THREE_PLACES = Decimal("0.001")


def _exact(value, places, message):
    rounded = value.quantize(places)
    if rounded != value:
        raise ValidationError(message)
    return rounded


@transaction.atomic
def create_recipe_version(*, menu_item, lines, yield_portions=1, notes="", actor=None):
    """Save a new recipe version. `lines` is a list of dicts:
    {"ingredient": Ingredient, "quantity": ..., "unit": optional, "waste_pct": optional}.
    """
    yield_portions = _exact(
        Decimal(yield_portions), THREE_PLACES, "Yield allows at most 3 decimal places."
    )
    if yield_portions <= 0:
        raise ValidationError("Yield must be greater than zero.")
    if not lines:
        raise ValidationError("A recipe needs at least one ingredient.")
    notes = notes.strip()
    if len(notes) > 255:
        raise ValidationError("Notes are limited to 255 characters.")

    # Lock the menu item row. Two people saving at the same moment now queue up
    # and get versions N+1 and N+2, instead of both computing N+1.
    menu_item = MenuItem.objects.select_for_update().get(pk=menu_item.pk)

    prepared, seen = [], set()
    for entry in lines:
        ingredient = entry["ingredient"]
        if ingredient.organization_id != menu_item.organization_id:
            raise ValidationError(
                "Ingredient belongs to a different organization.")
        if not ingredient.is_active:
            raise ValidationError(f"{ingredient.name} is inactive.")
        if ingredient.pk in seen:
            raise ValidationError(
                f"{ingredient.name} appears twice; combine the amounts.")
        seen.add(ingredient.pk)

        quantity = Decimal(entry["quantity"])
        unit = entry.get("unit")
        if unit:
            quantity = quantity * factor(unit, ingredient.base_unit)
        quantity = _exact(
            quantity, THREE_PLACES,
            f"{ingredient.name}: at most 3 decimals in {ingredient.base_unit}.",
        )
        if quantity <= 0:
            raise ValidationError(
                f"{ingredient.name}: quantity must be greater than zero.")

        waste = _exact(
            Decimal(entry.get("waste_pct") or 0), TWO_PLACES,
            f"{ingredient.name}: waste allows at most 2 decimal places.",
        )
        if waste < 0 or waste >= 100:
            raise ValidationError(
                f"{ingredient.name}: waste must be from 0 up to (not including) 100.")
        prepared.append((ingredient, quantity, waste))

    latest = Recipe.objects.filter(menu_item=menu_item).aggregate(
        latest=Max("version"))["latest"]
    recipe = Recipe.objects.create(
        menu_item=menu_item, version=(latest or 0) + 1,
        yield_portions=yield_portions, notes=notes, created_by=actor,
    )
    RecipeLine.objects.bulk_create(
        [
            RecipeLine(recipe=recipe, ingredient=ingredient,
                       quantity=quantity, waste_pct=waste)
            for ingredient, quantity, waste in prepared
        ]
    )
    return recipe
