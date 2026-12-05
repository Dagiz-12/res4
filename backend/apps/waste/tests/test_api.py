from decimal import Decimal

import pytest

from apps.inventory.models import BranchStock
from apps.waste import services
from apps.waste.models import WasteRecord

WASTE = "/api/v1/waste/"


def body(branch, menu, **extra):
    return {
        "branch": str(branch.public_id), "ingredient": str(menu.flour.public_id),
        "quantity": "400", "reason": "spoilage", **extra,
    }


@pytest.fixture
def chef(make_user, main):
    return make_user("chef", "Chef", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


@pytest.mark.django_db
def test_waste_endpoints_require_the_right_role(api_client, make_user, main, menu):
    assert api_client.post(WASTE, body(main, menu),
                           format="json").status_code == 401
    api_client.force_authenticate(user=make_user("cashier", "Cashier", main))
    assert api_client.post(WASTE, body(main, menu),
                           format="json").status_code == 403


@pytest.mark.django_db
def test_kitchen_staff_record_waste_without_seeing_costs(api_client, chef, main, menu):
    api_client.force_authenticate(user=chef)
    response = api_client.post(WASTE, body(
        main, menu, note="Dropped the tray"), format="json")
    assert response.status_code == 201
    data = response.json()
    assert data["reason"] == "spoilage" and data["recorded_by"] == "chef"
    assert not {"unit_cost", "cost_total", "cost_known"} & set(data)
    assert BranchStock.objects.get(
        branch=main, ingredient=menu.flour).quantity == Decimal("9600")
    # recording is not reviewing
    assert api_client.get(WASTE).status_code == 403


@pytest.mark.django_db
def test_invalid_waste_returns_400_and_changes_nothing(api_client, chef, main, bole, menu):
    api_client.force_authenticate(user=chef)
    for bad in (
        body(main, menu, reason="other"),
        body(main, menu, reason="mystery"),
        body(main, menu, quantity="0"),
        body(main, menu, ingredient="00000000-0000-0000-0000-000000000000"),
        body(bole, menu),  # not their branch
    ):
        assert api_client.post(WASTE, bad, format="json").status_code == 400
    assert WasteRecord.objects.count() == 0


@pytest.mark.django_db
def test_the_manager_sees_costs_filters_to_what_needs_review_and_reviews(
    api_client, chef, manager, main, bole, menu, make_user
):
    main.settings = {"waste_review_threshold": "10"}
    main.save()
    services.record_waste(branch=main, ingredient=menu.flour,
                          quantity=400, reason="spoilage", actor=chef)
    services.record_waste(branch=main, ingredient=menu.flour,
                          quantity=100, reason="spoilage", actor=chef)
    services.record_waste(  # another branch: invisible to this manager
        branch=bole, ingredient=menu.flour, quantity=50, reason="spoilage",
        actor=make_user("chef2", "Chef", bole),
    )

    api_client.force_authenticate(user=manager)
    everything = api_client.get(WASTE).json()["results"]
    assert len(everything) == 2 and Decimal(
        everything[1]["cost_total"]) == Decimal("20")
    pending = api_client.get(f"{WASTE}?pending=true").json()["results"]
    assert len(pending) == 1 and pending[0]["needs_review"] is True

    url = f"{WASTE}{pending[0]['public_id']}/review/"
    reviewed = api_client.post(url, {"note": "Checked"}, format="json")
    assert reviewed.status_code == 200 and reviewed.json()[
        "reviewed_by"] == "bm"
    assert api_client.post(
        url, {}, format="json").status_code == 400  # only once
    assert api_client.get(f"{WASTE}?pending=true").json()["results"] == []


@pytest.mark.django_db
def test_kitchen_staff_cannot_review(api_client, chef, main, menu):
    record = services.record_waste(
        branch=main, ingredient=menu.flour, quantity=10, reason="spoilage", actor=chef
    )
    api_client.force_authenticate(user=chef)
    assert api_client.post(
        f"{WASTE}{record.public_id}/review/", {}, format="json").status_code == 403
