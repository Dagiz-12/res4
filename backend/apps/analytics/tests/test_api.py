from datetime import timedelta

import pytest

from apps.accounts.models import Role, RolePermission, User
from apps.accounts.services import assign_role

from .helpers import by_name

SALES = "/api/v1/reports/sales-summary/"
ITEMS = "/api/v1/reports/item-performance/"


def query(branch, today, **overrides):
    params = {"branch": str(branch.public_id),
              "from": today.isoformat(), "to": today.isoformat()}
    params.update(overrides)
    return "?" + "&".join(f"{key}={value}" for key, value in params.items())


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


@pytest.fixture
def analyst(org, main):
    """Can see sales but holds no cost.view."""
    role = Role.objects.create(organization=org, name="Analyst")
    RolePermission.objects.create(role=role, codename="analytics.view")
    user = User.objects.create_user(
        username="analyst", password="x-Strong-pass-1", organization=org)
    assign_role(user=user, role=role, branch=main)
    return user


@pytest.mark.django_db
def test_reports_need_the_analytics_right(api_client, make_user, main, today):
    assert api_client.get(SALES + query(main, today)).status_code == 401
    for name, role in (("waiter", "Waiter"), ("chef", "Chef"), ("keeper", "Storekeeper")):
        api_client.force_authenticate(user=make_user(name, role, main))
        assert api_client.get(SALES + query(main, today)).status_code == 403
        assert api_client.get(ITEMS + query(main, today)).status_code == 403


@pytest.mark.django_db
def test_the_manager_gets_the_sales_summary_with_money_as_strings(
    api_client, manager, main, today, kitchen_order
):
    api_client.force_authenticate(user=manager)
    response = api_client.get(SALES + query(main, today))
    assert response.status_code == 200
    body = response.json()
    day = body["days"][0]
    assert (day["orders"], day["gross_sales"],
            day["net_sales"]) == (1, "200.00", "173.91")
    assert (day["cogs"], day["food_cost_pct"]) == ("80.00", "0.4600")
    assert body["totals"]["average_check"] == "200.00"
    assert body["by_channel"] == {
        "waiter": {"orders": 1, "net_sales": "173.91"}}


@pytest.mark.django_db
def test_without_cost_view_costs_and_margins_disappear(
    api_client, analyst, main, today, kitchen_order, full_menu
):
    api_client.force_authenticate(user=analyst)
    sales = api_client.get(SALES + query(main, today)).json()
    for row in [*sales["days"], sales["totals"]]:
        assert not {"cogs", "gross_margin", "food_cost_pct",
                    "cost_incomplete_lines"} & set(row)
    assert sales["totals"]["gross_sales"]  # revenue is still visible

    items = api_client.get(ITEMS + query(main, today)).json()
    assert items["items"] and "menu_engineering" not in items
    for row in items["items"]:
        assert row["units"] and row["net_revenue"]
        assert not {"unit_cost", "cost", "margin",
                    "classification", "loss_making"} & set(row)
    assert "margin" not in items["totals"]


@pytest.mark.django_db
def test_item_performance_shows_classes_and_loss_makers(api_client, manager, main, today, full_menu):
    api_client.force_authenticate(user=manager)
    body = api_client.get(ITEMS + query(main, today)).json()
    rows = by_name(body)
    assert rows["Burger"]["classification"] == "star" and rows["Burger"]["net_revenue"] == "1000.00"
    assert rows["Soup"]["classification"] == "dog" and rows["Soup"]["loss_making"] is True
    assert rows["Fries"]["food_cost_pct"] == "0.3333"
    assert body["menu_engineering"]["average_unit_margin"] == "61.20"
    assert body["target_food_cost_pct"] == "0.35"
    assert body["totals"]["margin"] == "1530.00"


@pytest.mark.django_db
def test_a_branch_you_may_not_analyze_does_not_exist_for_you(api_client, manager, bole, today):
    api_client.force_authenticate(user=manager)
    assert api_client.get(SALES + query(bole, today)).status_code == 404
    assert api_client.get(ITEMS + query(bole, today)).status_code == 404


@pytest.mark.django_db
def test_report_parameters_are_validated(api_client, manager, main, today):
    api_client.force_authenticate(user=manager)
    for url in (SALES, ITEMS):
        assert api_client.get(url).status_code == 400
        assert api_client.get(
            url + query(main, today, **{"from": "yesterday"})).status_code == 400
        assert api_client.get(
            url + query(main, today, to=(today - timedelta(days=3)).isoformat())).status_code == 400
        assert api_client.get(
            url + query(main, today, to=(today + timedelta(days=400)).isoformat())).status_code == 400
        assert api_client.get(
            url + "?from=2026-12-01&to=2026-12-02&branch=nope").status_code == 400
