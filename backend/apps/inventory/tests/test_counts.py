from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.inventory import counts
from apps.inventory.models import (
    BranchStock, CountStatus, Ingredient, MovementType, StockCount, StockMovement,
)
from apps.inventory.services import record_waste as stock_waste
from apps.tenancy.models import Organization


@pytest.fixture
def keeper(make_user, main):
    return make_user("keeper", "Storekeeper", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


def level(branch, ingredient):
    return BranchStock.objects.get(branch=branch, ingredient=ingredient).quantity


@pytest.mark.django_db
def test_only_one_count_can_be_open_per_branch(main, keeper):
    counts.start_count(branch=main, actor=keeper)
    with pytest.raises(ValidationError):
        counts.start_count(branch=main, actor=keeper)
    with pytest.raises(IntegrityError), transaction.atomic():  # the database says no too
        StockCount.objects.create(branch=main, started_by=keeper)


@pytest.mark.django_db
def test_a_line_captures_what_the_system_expected_and_recounts_replace_it(main, menu, keeper):
    count = counts.start_count(branch=main, actor=keeper)
    line = counts.record_count(
        count=count, ingredient=menu.flour, quantity=9800, actor=keeper)
    assert (line.counted_quantity, line.expected_quantity) == (
        Decimal("9800"), Decimal("10000"))
    assert line.variance == Decimal("-200")

    again = counts.record_count(
        count=count, ingredient=menu.flour, quantity="9.9", unit="kg", actor=keeper
    )
    assert again.pk == line.pk and again.counted_quantity == Decimal("9900")
    assert again.times_counted == 2 and count.lines.count() == 1


@pytest.mark.django_db
def test_invalid_counts_are_rejected(org, main, menu, keeper):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Ingredient.objects.create(
        organization=rival, name="Sugar", base_unit="g")
    inactive = Ingredient.objects.create(
        organization=org, name="Old", base_unit="g", is_active=False)
    count = counts.start_count(branch=main, actor=keeper)
    for ingredient, quantity, extra in (
        (menu.flour, -1, {}),
        (menu.flour, "1.0005", {}),
        (menu.flour, 1, {"unit": "l"}),
        (foreign, 1, {}),
        (inactive, 1, {}),
    ):
        with pytest.raises(ValidationError):
            counts.record_count(
                count=count, ingredient=ingredient, quantity=quantity, actor=keeper, **extra
            )
    assert count.lines.count() == 0


@pytest.mark.django_db
def test_posting_corrects_stock_to_the_count_at_the_current_average_cost(
    main, menu, keeper, manager
):
    count = counts.start_count(branch=main, actor=keeper)
    counts.record_count(count=count, ingredient=menu.flour,
                        quantity=9800, actor=keeper)
    counts.record_count(count=count, ingredient=menu.cheese,
                        quantity=10000, actor=keeper)  # exact

    posted = counts.post_count(count=count, actor=manager)
    assert posted.status == CountStatus.POSTED and posted.posted_by == manager
    assert level(main, menu.flour) == Decimal("9800")
    assert level(main, menu.cheese) == Decimal("10000")

    corrections = StockMovement.objects.filter(
        movement_type=MovementType.COUNT_CORRECTION)
    assert corrections.count() == 1  # the exact count needed no ledger entry
    move = corrections.get()
    assert move.quantity_delta == Decimal(
        "-200") and move.unit_cost == Decimal("0.05")
    assert (move.reference_type, move.created_by) == ("stock_count", manager)
    assert posted.lines.get(ingredient=menu.flour).movement == move

    with pytest.raises(ValidationError):
        counts.post_count(count=count, actor=manager)  # cannot post twice
    with pytest.raises(ValidationError):
        counts.record_count(
            count=count, ingredient=menu.flour, quantity=1, actor=keeper)


@pytest.mark.django_db
def test_a_line_measures_the_gap_at_counting_time_not_a_target_level(main, menu, keeper, manager):
    count = counts.start_count(branch=main, actor=keeper)
    counts.record_count(count=count, ingredient=menu.flour,
                        quantity=9800, actor=keeper)  # -200
    stock_waste(branch=main, ingredient=menu.flour,
                quantity=400, reason="Spilled")  # after counting
    assert level(main, menu.flour) == Decimal("9600")
    counts.post_count(count=count, actor=manager)
    # 9800 on the shelf, minus the later 400
    assert level(main, menu.flour) == Decimal("9400")


@pytest.mark.django_db
def test_counting_something_with_no_stock_record_expects_zero(org, main, keeper, manager):
    salt = Ingredient.objects.create(
        organization=org, name="Salt", base_unit="g")
    count = counts.start_count(branch=main, actor=keeper)
    line = counts.record_count(
        count=count, ingredient=salt, quantity=500, actor=keeper)
    assert line.expected_quantity == 0
    counts.post_count(count=count, actor=manager)
    assert level(main, salt) == Decimal("500")


@pytest.mark.django_db
def test_empty_counts_cannot_be_posted_and_cancelled_ones_free_the_branch(main, keeper, manager):
    count = counts.start_count(branch=main, actor=keeper)
    with pytest.raises(ValidationError):
        counts.post_count(count=count, actor=manager)
    assert counts.cancel_count(count=count).status == CountStatus.CANCELLED
    assert counts.start_count(
        branch=main, actor=keeper).status == CountStatus.OPEN
