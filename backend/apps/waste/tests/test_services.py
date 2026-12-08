from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.inventory.models import BranchStock
from apps.inventory.services import receive_stock
from apps.tenancy.models import Organization
from apps.inventory.models import Ingredient
from apps.waste import services
from apps.waste.models import WasteRecord


@pytest.fixture
def chef(make_user, main):
    return make_user("chef", "Chef", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


def flour_level(branch, menu):
    return BranchStock.objects.get(branch=branch, ingredient=menu.flour).quantity


@pytest.mark.django_db
def test_waste_removes_stock_and_freezes_the_cost(main, menu, chef):
    record = services.record_waste(
        branch=main, ingredient=menu.flour, quantity=400, reason="spoilage",
        note="Left out overnight", actor=chef,
    )
    assert flour_level(main, menu) == Decimal("9600")
    assert (record.unit_cost, record.cost_total, record.cost_known) == (
        Decimal("0.05"), Decimal("20"), True,
    )
    assert record.movement.movement_type == "waste" and record.movement.created_by == chef
    assert record.movement.reason == "Spoiled: Left out overnight"
    assert record.needs_review is False

    receive_stock(branch=main, ingredient=menu.flour,
                  quantity=10000, unit_cost="0.10")
    assert WasteRecord.objects.get().cost_total == Decimal(
        "20")  # frozen: the price change is irrelevant


@pytest.mark.django_db
def test_expensive_waste_is_flagged_for_review(main, menu, chef):
    main.settings = {"waste_review_threshold": "10"}
    main.save()
    big = services.record_waste(
        branch=main, ingredient=menu.flour, quantity=400, reason="spoilage", actor=chef
    )  # 20
    small = services.record_waste(
        branch=main, ingredient=menu.flour, quantity=100, reason="spoilage", actor=chef
    )  # 5
    assert (big.needs_review, small.needs_review) == (True, False)


@pytest.mark.django_db
def test_waste_with_an_unknown_cost_is_always_flagged(bole, menu, make_user):
    record = services.record_waste(  # Bole has never bought flour
        branch=bole, ingredient=menu.flour, quantity=50, reason="spill_drop",
        actor=make_user("chef2", "Chef", bole),
    )
    assert record.cost_known is False and record.needs_review is True


@pytest.mark.django_db
def test_units_are_converted(main, menu, chef):
    services.record_waste(
        branch=main, ingredient=menu.flour, quantity="0.5", unit="kg", reason="expired", actor=chef
    )
    assert flour_level(main, menu) == Decimal("9500")


@pytest.mark.django_db
def test_invalid_waste_is_rejected_and_changes_nothing(main, menu, chef):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Ingredient.objects.create(
        organization=rival, name="Sugar", base_unit="g")
    base = dict(branch=main, ingredient=menu.flour,
                quantity=10, reason="spoilage", actor=chef)
    for bad in (
        {"reason": "other"},            # "other" needs a description
        {"reason": "mystery"},
        {"quantity": 0},
        {"quantity": -5},
        {"quantity": "1.2345"},
        {"unit": "l"},
        {"ingredient": foreign},
        {"actor": None},
        {"note": "x" * 201},
    ):
        with pytest.raises(ValidationError):
            services.record_waste(**{**base, **bad})
    assert WasteRecord.objects.count() == 0
    assert flour_level(main, menu) == Decimal("10000")


@pytest.mark.django_db
def test_review_is_once_only_and_never_by_the_person_who_recorded_it(main, menu, chef, manager):
    main.settings = {"waste_review_threshold": "10"}
    main.save()
    record = services.record_waste(
        branch=main, ingredient=menu.flour, quantity=400, reason="spoilage", actor=chef
    )
    with pytest.raises(ValidationError):
        services.review_waste(record=record, actor=chef)
    reviewed = services.review_waste(
        record=record, actor=manager, note="Checked the fridge log")
    assert reviewed.reviewed_by == manager and reviewed.reviewed_at is not None
    with pytest.raises(ValidationError):
        services.review_waste(record=record, actor=manager)

    own = services.record_waste(
        branch=main, ingredient=menu.flour, quantity=400, reason="spoilage", actor=manager
    )
    # managers cannot approve their own entries either
    with pytest.raises(ValidationError):
        services.review_waste(record=own, actor=manager)


@pytest.mark.django_db
def test_nonsense_review_thresholds_fall_back_to_the_default(main):
    for raw in ("NaN", "Infinity", "-5", "banana", None):
        main.settings = {"waste_review_threshold": raw}
        assert services.review_threshold(main) == Decimal("500")
