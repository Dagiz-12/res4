from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.core.models import AppendOnlyError
from apps.inventory.models import BranchStock, Ingredient, MovementType, StockMovement
from apps.inventory.services import adjust_stock, receive_stock, record_waste
from apps.tenancy.models import Branch, Organization


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Demo Group", slug="demo")


@pytest.fixture
def branch(org):
    return Branch.objects.create(organization=org, name="Main", code="MAIN")


@pytest.fixture
def flour(org):
    return Ingredient.objects.create(organization=org, name="Flour", base_unit="g")


def stock_of(branch, ingredient):
    return BranchStock.objects.get(branch=branch, ingredient=ingredient)


@pytest.mark.django_db
def test_first_purchase_sets_quantity_and_cost(branch, flour):
    receive_stock(branch=branch, ingredient=flour,
                  quantity=1000, unit_cost="0.05")
    stock = stock_of(branch, flour)
    assert stock.quantity == Decimal("1000")
    assert stock.avg_cost == Decimal("0.05")


@pytest.mark.django_db
def test_second_purchase_produces_weighted_average(branch, flour):
    receive_stock(branch=branch, ingredient=flour,
                  quantity=1000, unit_cost="0.05")
    receive_stock(branch=branch, ingredient=flour,
                  quantity=1000, unit_cost="0.07")
    stock = stock_of(branch, flour)
    assert stock.quantity == Decimal("2000")
    assert stock.avg_cost == Decimal("0.06")


@pytest.mark.django_db
def test_waste_removes_stock_at_current_average_and_keeps_it(branch, flour):
    receive_stock(branch=branch, ingredient=flour,
                  quantity=1000, unit_cost="0.05")
    movement = record_waste(branch=branch, ingredient=flour,
                            quantity=200, reason="Spilled")
    stock = stock_of(branch, flour)
    assert movement.quantity_delta == Decimal("-200")
    assert movement.unit_cost == Decimal("0.05")
    assert stock.quantity == Decimal("800")
    assert stock.avg_cost == Decimal("0.05")


@pytest.mark.django_db
def test_waste_and_adjustment_require_a_reason(branch, flour):
    receive_stock(branch=branch, ingredient=flour,
                  quantity=1000, unit_cost="0.05")
    with pytest.raises(ValidationError):
        record_waste(branch=branch, ingredient=flour, quantity=10, reason="  ")
    with pytest.raises(ValidationError):
        adjust_stock(branch=branch, ingredient=flour,
                     quantity_delta=-10, reason="")


@pytest.mark.django_db
def test_ledger_always_adds_up_to_the_stock_level(branch, flour):
    receive_stock(branch=branch, ingredient=flour,
                  quantity=1000, unit_cost="0.05")
    record_waste(branch=branch, ingredient=flour,
                 quantity=150, reason="Spoiled")
    adjust_stock(branch=branch, ingredient=flour,
                 quantity_delta=25, reason="Found a bag")
    receive_stock(branch=branch, ingredient=flour,
                  quantity="500.5", unit_cost="0.06")

    movements = StockMovement.objects.filter(
        branch=branch, ingredient=flour).order_by("id")
    total = sum(m.quantity_delta for m in movements)
    assert total == stock_of(branch, flour).quantity
    assert movements.last().balance_after == total


@pytest.mark.django_db
def test_negative_stock_is_allowed_and_next_purchase_resets_the_average(branch, flour):
    record_waste(branch=branch, ingredient=flour, quantity=500,
                 reason="Sold before delivery was logged")
    assert stock_of(branch, flour).quantity == Decimal("-500")
    receive_stock(branch=branch, ingredient=flour,
                  quantity=1000, unit_cost="0.10")
    stock = stock_of(branch, flour)
    assert stock.quantity == Decimal("500")
    assert stock.avg_cost == Decimal("0.10")


@pytest.mark.django_db
def test_purchase_in_kilograms_is_converted_to_the_base_unit(branch, flour):
    receive_stock(branch=branch, ingredient=flour,
                  quantity=2, unit_cost=90, unit="kg")
    stock = stock_of(branch, flour)
    assert stock.quantity == Decimal("2000")
    assert stock.avg_cost == Decimal("0.09")


@pytest.mark.django_db
def test_incompatible_unit_is_rejected(branch, flour):
    with pytest.raises(ValidationError):
        receive_stock(branch=branch, ingredient=flour,
                      quantity=1, unit_cost=10, unit="l")


@pytest.mark.django_db
def test_too_many_decimals_and_zero_are_rejected(branch, flour):
    with pytest.raises(ValidationError):
        receive_stock(branch=branch, ingredient=flour,
                      quantity="1.2345", unit_cost="0.05")
    with pytest.raises(ValidationError):
        adjust_stock(branch=branch, ingredient=flour,
                     quantity_delta=0, reason="nothing")


@pytest.mark.django_db
def test_ingredient_from_another_organization_is_rejected(branch):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Ingredient.objects.create(
        organization=rival, name="Sugar", base_unit="g")
    with pytest.raises(ValidationError):
        receive_stock(branch=branch, ingredient=foreign,
                      quantity=100, unit_cost="0.02")


@pytest.mark.django_db
def test_ingredient_names_are_unique_per_organization_ignoring_case(org, flour):
    with pytest.raises(IntegrityError), transaction.atomic():
        Ingredient.objects.create(
            organization=org, name="FLOUR", base_unit="g")
    other = Organization.objects.create(name="Other", slug="other")
    Ingredient.objects.create(
        organization=other, name="Flour", base_unit="g")  # allowed


@pytest.mark.django_db
def test_movements_cannot_be_changed_or_deleted(branch, flour):
    movement = receive_stock(
        branch=branch, ingredient=flour, quantity=100, unit_cost="0.05")
    movement.reason = "tampered"
    with pytest.raises(AppendOnlyError):
        movement.save()
    with pytest.raises(AppendOnlyError):
        StockMovement.objects.all().update(reason="tampered")
    with pytest.raises(AppendOnlyError):
        StockMovement.objects.all().delete()
    with pytest.raises(AppendOnlyError):
        movement.delete()


@pytest.mark.django_db
def test_database_rejects_a_movement_whose_sign_contradicts_its_type(branch, flour):
    # Bypass the service on purpose: the database must still say no.
    with pytest.raises(IntegrityError), transaction.atomic():
        StockMovement.objects.create(
            branch=branch, ingredient=flour, movement_type=MovementType.WASTE,
            quantity_delta=Decimal("5"), unit_cost=0, balance_after=5, avg_cost_after=0,
        )
