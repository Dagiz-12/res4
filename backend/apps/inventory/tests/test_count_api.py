from decimal import Decimal

import pytest

from apps.inventory import counts
from apps.inventory.models import BranchStock

COUNTS = "/api/v1/stock/counts/"


@pytest.fixture
def keeper(make_user, main):
    return make_user("keeper", "Storekeeper", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


@pytest.mark.django_db
def test_counts_require_the_right_role(api_client, make_user, main):
    assert api_client.get(COUNTS).status_code == 401
    api_client.force_authenticate(user=make_user("waiter", "Waiter", main))
    assert api_client.get(COUNTS).status_code == 403
    assert api_client.post(COUNTS, {"branch": str(
        main.public_id)}, format="json").status_code == 403


@pytest.mark.django_db
def test_the_storekeeper_counts_blind_and_the_manager_posts(api_client, main, menu, keeper, manager):
    api_client.force_authenticate(user=keeper)
    started = api_client.post(
        COUNTS, {"branch": str(main.public_id)}, format="json")
    assert started.status_code == 201
    count_id = started.json()["public_id"]

    added = api_client.post(
        f"{COUNTS}{count_id}/lines/",
        {"ingredient": str(menu.flour.public_id), "quantity": "9800"}, format="json",
    )
    assert added.status_code == 201
    row = added.json()["lines"][0]
    assert row["counted_quantity"] == "9800.000"
    assert "expected_quantity" not in row and "variance" not in row  # blind
    # counters cannot post
    assert api_client.post(f"{COUNTS}{count_id}/post/").status_code == 403

    api_client.force_authenticate(user=manager)
    detail = api_client.get(f"{COUNTS}{count_id}/").json()["lines"][0]
    assert detail["expected_quantity"] == "10000.000" and detail["variance"] == "-200.000"
    posted = api_client.post(f"{COUNTS}{count_id}/post/")
    assert posted.status_code == 200 and posted.json()["status"] == "posted"
    assert BranchStock.objects.get(
        branch=main, ingredient=menu.flour).quantity == Decimal("9800")
    assert api_client.post(
        f"{COUNTS}{count_id}/post/").status_code == 400  # already posted


@pytest.mark.django_db
def test_nothing_can_be_added_after_posting_and_bad_input_is_rejected(
    api_client, main, menu, keeper, manager
):
    count = counts.start_count(branch=main, actor=keeper)
    api_client.force_authenticate(user=keeper)
    line_url = f"{COUNTS}{count.public_id}/lines/"
    for bad in (
        {"ingredient": str(menu.flour.public_id), "quantity": "-1"},
        {"ingredient": "00000000-0000-0000-0000-000000000000", "quantity": "1"},
        {"ingredient": str(menu.flour.public_id),
         "quantity": "1", "unit": "l"},
    ):
        assert api_client.post(line_url, bad, format="json").status_code == 400
    counts.record_count(count=count, ingredient=menu.flour,
                        quantity=1, actor=keeper)
    counts.post_count(count=count, actor=manager)
    good = {"ingredient": str(menu.flour.public_id), "quantity": "5"}
    assert api_client.post(line_url, good, format="json").status_code == 400


@pytest.mark.django_db
def test_counts_are_scoped_to_your_branch(api_client, main, bole, keeper, make_user):
    elsewhere = counts.start_count(
        branch=bole, actor=make_user("keeper2", "Storekeeper", bole))
    api_client.force_authenticate(user=keeper)
    assert api_client.post(COUNTS, {"branch": str(
        bole.public_id)}, format="json").status_code == 400
    assert api_client.get(f"{COUNTS}{elsewhere.public_id}/").status_code == 404
    assert api_client.get(COUNTS).json()["results"] == []
    assert api_client.get(f"{COUNTS}?status=bogus").status_code == 400
