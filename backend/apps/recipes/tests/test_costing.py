from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.catalog.models import BranchMenuItem, Category, MenuItem
from apps.core.models import AppendOnlyError
from apps.inventory.models import Ingredient
from apps.inventory.services import receive_stock
from apps.recipes.costing import current_recipe, item_economics, recipe_cost
from apps.recipes.models import Recipe, RecipeLine
from apps.recipes.services import create_recipe_version
from apps.tenancy.models import Branch, Organization


@pytest.fixture
def pizza(org):
    category = Category.objects.create(organization=org, name="Mains")
    return MenuItem.objects.create(
        organization=org, category=category, name="Pizza", base_price=Decimal("100.00")
    )


@pytest.fixture
def flour(org):
    return Ingredient.objects.create(organization=org, name="Flour", base_unit="g")


@pytest.fixture
def cheese(org):
    return Ingredient.objects.create(organization=org, name="Cheese", base_unit="g")


def stock(branch, ingredient, cost, quantity=10000):
    receive_stock(branch=branch, ingredient=ingredient,
                  quantity=quantity, unit_cost=cost)


def margherita(pizza, flour, cheese, **kwargs):
    return create_recipe_version(
        menu_item=pizza,
        lines=[{"ingredient": flour, "quantity": 200},
               {"ingredient": cheese, "quantity": 100}],
        **kwargs,
    )


# ---------- costing ----------

@pytest.mark.django_db
def test_cost_is_amount_times_average_cost_summed(main, pizza, flour, cheese):
    stock(main, flour, "0.05")
    stock(main, cheese, "0.30")
    result = recipe_cost(margherita(pizza, flour, cheese), main)
    assert result.cost == Decimal("40")  # 200 x 0.05 + 100 x 0.30
    assert result.complete


@pytest.mark.django_db
def test_waste_increases_the_amount_pulled_from_stock(org, main, pizza):
    onion = Ingredient.objects.create(
        organization=org, name="Onion", base_unit="g")
    stock(main, onion, "0.01")
    recipe = create_recipe_version(
        menu_item=pizza, lines=[
            {"ingredient": onion, "quantity": 100, "waste_pct": 20}]
    )
    result = recipe_cost(recipe, main)
    assert result.lines[0].quantity == Decimal("125")  # 100 / (1 - 0.20)
    assert result.cost == Decimal("1.25")


@pytest.mark.django_db
def test_batch_yield_divides_the_cost_per_portion(main, pizza, flour):
    stock(main, flour, "0.05")
    recipe = create_recipe_version(
        menu_item=pizza, lines=[{"ingredient": flour, "quantity": 400}], yield_portions=4
    )
    assert recipe_cost(recipe, main).cost == Decimal(
        "5")  # 400 g makes 4 portions


@pytest.mark.django_db
def test_units_are_converted_to_the_base_unit_when_saved(pizza, flour):
    recipe = create_recipe_version(
        menu_item=pizza, lines=[
            {"ingredient": flour, "quantity": "0.2", "unit": "kg"}]
    )
    assert recipe.lines.get().quantity == Decimal("200")


@pytest.mark.django_db
def test_cost_follows_the_weighted_average_without_touching_the_recipe(main, pizza, flour, cheese):
    stock(main, flour, "0.05")
    stock(main, cheese, "0.30")
    recipe = margherita(pizza, flour, cheese)
    assert recipe_cost(recipe, main).cost == Decimal("40")
    # equal quantity at a higher price: average becomes 0.06
    stock(main, flour, "0.07")
    assert recipe_cost(recipe, main).cost == Decimal("42")  # 200 x 0.06 + 30


@pytest.mark.django_db
def test_an_ingredient_with_no_known_cost_is_flagged_not_hidden(main, pizza, flour, cheese):
    stock(main, flour, "0.05")  # cheese was never bought at this branch
    result = recipe_cost(margherita(pizza, flour, cheese), main)
    assert result.missing == ["Cheese"]
    assert not result.complete
    assert result.cost == Decimal("10")


@pytest.mark.django_db
def test_the_same_recipe_costs_differently_per_branch(org, main, bole, pizza, flour, cheese):
    for branch, flour_cost in ((main, "0.05"), (bole, "0.10")):
        stock(branch, flour, flour_cost)
        stock(branch, cheese, "0.30")
    recipe = margherita(pizza, flour, cheese)
    assert recipe_cost(recipe, main).cost == Decimal("40")
    assert recipe_cost(recipe, bole).cost == Decimal("50")


# ---------- economics ----------

@pytest.mark.django_db
def test_margin_is_computed_on_the_price_without_tax(main, pizza, flour, cheese):
    stock(main, flour, "0.05")
    stock(main, cheese, "0.30")
    margherita(pizza, flour, cheese)
    result = item_economics(pizza, main)  # 100 includes 15% tax by default
    assert result.net_price == Decimal("86.96")
    assert result.margin == Decimal("46.96")
    assert result.food_cost_pct == Decimal("0.4600")
    assert result.margin_pct == Decimal("0.5400")


@pytest.mark.django_db
def test_prices_that_exclude_tax_are_used_as_they_are(org, main, pizza, flour, cheese):
    stock(main, flour, "0.05")
    stock(main, cheese, "0.30")
    margherita(pizza, flour, cheese)
    org.prices_include_tax = False
    org.save()
    result = item_economics(pizza, main)
    assert result.net_price == Decimal("100.00")
    assert result.margin == Decimal("60.00")


@pytest.mark.django_db
def test_a_branch_price_override_replaces_the_base_price(main, bole, pizza, flour, cheese):
    for branch in (main, bole):
        stock(branch, flour, "0.05")
        stock(branch, cheese, "0.30")
    margherita(pizza, flour, cheese)
    BranchMenuItem.objects.create(
        branch=bole, menu_item=pizza, price=Decimal("120.00"))
    assert item_economics(pizza, main).price == Decimal("100.00")
    assert item_economics(pizza, bole).price == Decimal("120.00")


@pytest.mark.django_db
def test_an_item_without_a_recipe_has_no_economics(main, pizza):
    assert item_economics(pizza, main) is None


# ---------- versions and immutability ----------

@pytest.mark.django_db
def test_each_save_creates_a_new_version_and_old_ones_survive(pizza, flour, cheese):
    first = margherita(pizza, flour, cheese)
    second = create_recipe_version(menu_item=pizza, lines=[
                                   {"ingredient": flour, "quantity": 250}])
    assert (first.version, second.version) == (1, 2)
    assert current_recipe(pizza).version == 2
    assert first.lines.count() == 2  # the old recipe is untouched
    assert second.lines.count() == 1


@pytest.mark.django_db
def test_recipes_cannot_be_edited_or_deleted(pizza, flour, cheese):
    recipe = margherita(pizza, flour, cheese)
    recipe.notes = "tampered"
    with pytest.raises(AppendOnlyError):
        recipe.save()
    line = recipe.lines.first()
    line.quantity = Decimal("1")
    with pytest.raises(AppendOnlyError):
        line.save()
    with pytest.raises(AppendOnlyError):
        RecipeLine.objects.all().update(quantity=1)
    with pytest.raises(AppendOnlyError):
        Recipe.objects.all().delete()


# ---------- validation ----------

@pytest.mark.django_db
def test_invalid_recipes_are_rejected_and_leave_nothing_behind(org, pizza, flour):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Ingredient.objects.create(
        organization=rival, name="Sugar", base_unit="g")
    inactive = Ingredient.objects.create(
        organization=org, name="Old", base_unit="g", is_active=False
    )
    bad_inputs = [
        [],
        [{"ingredient": flour, "quantity": 100}, {
            "ingredient": flour, "quantity": 50}],
        [{"ingredient": flour, "quantity": 0}],
        [{"ingredient": flour, "quantity": 100, "waste_pct": 100}],
        # litres cannot become grams
        [{"ingredient": flour, "quantity": 100, "unit": "l"}],
        [{"ingredient": flour, "quantity": "1.0005"}],  # 4 decimals
        [{"ingredient": foreign, "quantity": 100}],
        [{"ingredient": inactive, "quantity": 100}],
    ]
    for lines in bad_inputs:
        with pytest.raises(ValidationError):
            create_recipe_version(menu_item=pizza, lines=lines)
    assert Recipe.objects.count() == 0


@pytest.mark.django_db
def test_the_database_enforces_version_and_waste_rules_on_its_own(org, pizza, flour):
    recipe = create_recipe_version(menu_item=pizza, lines=[
                                   {"ingredient": flour, "quantity": 100}])
    other = Ingredient.objects.create(
        organization=org, name="Salt", base_unit="g")
    with pytest.raises(IntegrityError), transaction.atomic():
        Recipe.objects.create(menu_item=pizza, version=recipe.version)
    with pytest.raises(IntegrityError), transaction.atomic():
        RecipeLine.objects.create(
            recipe=recipe, ingredient=other, quantity=1, waste_pct=100)
