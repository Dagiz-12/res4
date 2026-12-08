from decimal import Decimal

import pytest

from apps.analytics.pricing import ceil_to_step, floor_to_step, price_suggestions, step_up
from apps.catalog.models import BranchMenuItem
from apps.inventory.models import BranchStock
from apps.inventory.services import receive_stock

from .helpers import add_dish


def named(report):
    return {row["name"]: row for row in report["suggestions"]}


def test_the_rounding_and_step_rules():
    assert ceil_to_step(Decimal("57.14"), Decimal("1")) == Decimal("58")
    assert ceil_to_step(Decimal("57.14"), Decimal("5")) == Decimal("60")
    assert floor_to_step(Decimal("46.9"), Decimal("1")) == Decimal("46")
    d = Decimal
    assert step_up(d(40), d(58), d(1), d("0.15")) == d(46)    # capped at +15%
    assert step_up(d(40), d(58), d(1), d("0.01")) == d(
        41)    # at least one step
    assert step_up(d(40), d(42), d(1), d("0.15")) == d(
        42)    # never beyond the target
    assert step_up(d(0), d(30), d(5), d("0.15")) == d(
        30)     # no price yet: go straight to target


@pytest.mark.django_db
def test_only_the_loss_maker_needs_attention_in_a_healthy_menu(main, today, menu, full_menu):
    menu.pizza.is_active = False
    menu.pizza.save()
    report = price_suggestions(main, today, today)
    assert [row["name"] for row in report["suggestions"]] == ["Soup"]
    soup = report["suggestions"][0]
    assert (soup["action"], soup["priority"], soup["classification"]) == (
        "review_or_remove", "critical", "dog")
    # price is not the lever for this dish
    assert soup["suggested_price"] is None
    assert (soup["unit_cost"], soup["target_price"], soup["food_cost_pct"]) == (
        Decimal("30"), Decimal("86.00"), Decimal("1.5000"),
    )
    assert len(soup["reasons"]) >= 2
    everything = price_suggestions(main, today, today, include_ok=True)
    assert [row["name"] for row in everything["suggestions"]] == [
        "Soup", "Burger", "Fries", "Steak"]
    assert {row["action"] for row in everything["suggestions"][1:]} == {"none"}


@pytest.mark.django_db
def test_a_popular_thin_margin_dish_gets_a_capped_price_rise(main, today, scenario):
    scenario()
    report = price_suggestions(main, today, today)
    assert [row["name"] for row in report["suggestions"]] == ["Pasta"]
    pasta = report["suggestions"][0]
    assert (pasta["action"], pasta["classification"], pasta["priority"]) == (
        "raise_price", "plowhorse", "high")
    assert (pasta["current_price"], pasta["target_price"], pasta["suggested_price"]) == (
        Decimal("40.00"), Decimal("58.00"), Decimal("46.00"),
    )
    assert pasta["reaches_target"] is False and pasta["price_increase_pct"] == Decimal(
        "0.1500")
    assert (pasta["food_cost_pct"], pasta["suggested_food_cost_pct"]) == (
        Decimal("0.5000"), Decimal("0.4348"))
    assert (pasta["units_sold"], pasta["static_impact"]) == (
        10, Decimal("60.00"))
    assert "capped" in " ".join(pasta["reasons"])


@pytest.mark.django_db
def test_a_best_seller_gets_half_the_step(main, today, scenario):
    # Salad now costs 40 on a price of 100: 40% food cost
    scenario(salad_grams=800)
    rows = named(price_suggestions(main, today, today))
    assert set(rows) == {
        "Pasta", "Salad"} and rows["Salad"]["classification"] == "star"
    assert rows["Salad"]["suggested_price"] == Decimal(
        "107.00")  # +7.5%, not +15%
    assert rows["Salad"]["priority"] == "medium" and rows["Pasta"]["suggested_price"] == Decimal(
        "46.00")


@pytest.mark.django_db
def test_an_unpopular_but_profitable_dish_is_held_not_repriced(main, today, scenario):
    # food cost 40%, margin 120, one sale: a puzzle
    scenario(cake=("200", 1600))
    cake = named(price_suggestions(main, today, today))["Cake"]
    assert (cake["classification"], cake["action"],
            cake["priority"]) == ("puzzle", "hold", "low")
    assert cake["suggested_price"] is None and "Promote" in " ".join(
        cake["reasons"])


@pytest.mark.django_db
def test_tax_inclusive_prices_and_items_with_no_sales(main, today, menu):
    pizza = named(price_suggestions(main, today, today))[
        "Pizza"]  # 100 incl. 15% tax, cost 40
    assert pizza["net_price"] == Decimal(
        "86.96") and pizza["food_cost_pct"] == Decimal("0.4600")
    assert (pizza["target_price"], pizza["suggested_price"]) == (
        Decimal("132.00"), Decimal("115.00"))
    assert pizza["suggested_food_cost_pct"] == Decimal(
        "0.4000")  # 115 less tax is 100 of revenue
    assert pizza["classification"] is None and pizza["static_impact"] == Decimal(
        "0.00")
    assert pizza["priority"] == "high"
    assert any("no sales" in reason for reason in pizza["reasons"])


@pytest.mark.django_db
def test_unknown_costs_produce_a_fix_not_a_number(bole, today, menu):
    pizza = named(price_suggestions(bole, today, today))[
        "Pizza"]  # Bole never bought the ingredients
    assert pizza["action"] == "fix_costs" and set(
        pizza["missing_costs"]) == {"Flour", "Cheese"}
    assert pizza["suggested_price"] is None and pizza["target_price"] is None


@pytest.mark.django_db
def test_items_without_recipes_or_availability_are_skipped_and_counted(org, main, today, menu):
    add_dish(org, menu, "Water", "20")  # no recipe
    retired = add_dish(org, menu, "Retired", "20", 100)
    type(retired).objects.filter(pk=retired.pk).update(is_active=False)
    BranchMenuItem.objects.create(
        branch=main, menu_item=menu.pizza, is_available=False)
    report = price_suggestions(main, today, today, include_ok=True)
    assert report["skipped"] == {"no_recipe": 1, "unavailable": 1}
    assert report["suggestions"] == []


@pytest.mark.django_db
def test_cost_drift_since_the_units_were_sold_is_reported(main, today, menu, scenario):
    scenario()
    level = BranchStock.objects.get(
        branch=main, ingredient=menu.flour).quantity
    receive_stock(branch=main, ingredient=menu.flour,
                  quantity=level, unit_cost="0.10")  # average becomes 0.075
    pasta = named(price_suggestions(main, today, today))["Pasta"]
    # 400 g x 0.075 (it was 20 when sold)
    assert pasta["unit_cost"] == Decimal("30")
    assert pasta["cost_change_pct"] == Decimal("0.5000")
    assert any("higher" in reason for reason in pasta["reasons"])


@pytest.mark.django_db
def test_branch_settings_tune_the_advice_and_nonsense_falls_back(main, today, scenario):
    scenario()
    main.settings = {"target_food_cost_pct": "0.30",
                     "price_rounding_step": "5", "max_price_increase_pct": "0.20"}
    pasta = named(price_suggestions(main, today, today))["Pasta"]
    assert (pasta["target_price"], pasta["suggested_price"]) == (
        Decimal("70.00"), Decimal("45.00"))

    main.settings = {"target_food_cost_pct": "NaN",
                     "price_rounding_step": "0", "max_price_increase_pct": "banana"}
    report = price_suggestions(main, today, today)
    assert report["settings"] == {
        "target_food_cost_pct": Decimal("0.35"), "price_rounding_step": Decimal("1"),
        "max_price_increase_pct": Decimal("0.15"),
    }
