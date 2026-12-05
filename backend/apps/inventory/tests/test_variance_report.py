from datetime import timedelta
from decimal import Decimal

import pytest

from apps.accounts.models import Role, RolePermission, User
from apps.accounts.services import assign_role
from apps.inventory import counts
from apps.inventory.reports import variance_report
from apps.inventory.services import receive_stock
from apps.inventory.services import record_waste as stock_waste
from apps.orders import services as orders
from apps.tenancy.business_day import business_date

URL = "/api/v1/reports/stock-variance/"


@pytest.fixture
def story(main, table, menu, make_user):
    """One trading day at Main. The menu fixture bought 10,000 g flour at 0.05 and
    10,000 g cheese at 0.30. Then: two pizzas sold, 100 g flour binned, a delivery
    of 5,000 g flour at 0.07, and a count that finds 200 g of flour missing."""
    keeper = make_user("keeper", "Storekeeper", main)
    manager = make_user("bm", "Branch Manager", main)

    order, _ = orders.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    orders.add_line(order=order, menu_item=menu.pizza, quantity=2)
    # uses 400 g flour and 200 g cheese
    order = orders.send_to_kitchen(order=order)
    stock_waste(branch=main, ingredient=menu.flour,
                quantity=100, reason="Spilled")
    receive_stock(branch=main, ingredient=menu.flour,
                  quantity=5000, unit_cost="0.07")

    count = counts.start_count(branch=main, actor=keeper)
    # The ledger says 14,500 g flour and 9,800 g cheese.
    counts.record_count(count=count, ingredient=menu.flour,
                        quantity=14300, actor=keeper)
    counts.record_count(count=count, ingredient=menu.cheese,
                        quantity=9800, actor=keeper)
    counts.post_count(count=count, actor=manager)
    return {"order": order, "manager": manager, "today": business_date(main)}


def rows_by_name(report):
    return {row["ingredient_name"]: row for row in report["rows"]}


@pytest.mark.django_db
def test_the_report_separates_sold_wasted_and_unexplained(main, story):
    today = story["today"]
    report = variance_report(main, today, today)
    flour = rows_by_name(report)["Flour"]

    assert flour["opening"] == Decimal("0")
    assert flour["received"] == Decimal("15000")
    assert flour["theoretical_usage"] == Decimal("400")
    assert flour["waste"] == Decimal("100")
    assert flour["count_corrections"] == Decimal("-200")
    assert flour["closing"] == Decimal("14300")
    assert flour["counted"] is True
    assert flour["unexplained_loss"] == Decimal("200")
    assert flour["unexplained_pct"] == Decimal(
        "0.5000")  # 200 g missing against 400 g sold
    assert flour["theoretical_usage_value"] == Decimal("20.00")   # 400 x 0.05
    assert flour["waste_value"] == Decimal("5.00")                # 100 x 0.05
    assert flour["unexplained_loss_value"] == Decimal(
        "11.38")    # 200 x 0.056897, the new average


@pytest.mark.django_db
def test_an_exact_count_shows_as_counted_with_nothing_missing(main, story):
    cheese = rows_by_name(variance_report(
        main, story["today"], story["today"]))["Cheese"]
    assert cheese["counted"] is True and cheese["unexplained_loss"] == Decimal(
        "0")
    assert cheese["unexplained_pct"] == Decimal("0.0000")


@pytest.mark.django_db
def test_every_row_obeys_the_ledger_identity(main, story):
    for row in variance_report(main, story["today"], story["today"])["rows"]:
        assert (
            row["opening"] + row["received"] -
            row["theoretical_usage"] - row["waste"]
            - row["other_outflow"] + row["adjustments"] +
            row["count_corrections"]
        ) == row["closing"], row["ingredient_name"]


@pytest.mark.django_db
def test_theoretical_usage_equals_the_cost_frozen_on_the_order(main, story):
    totals = variance_report(main, story["today"], story["today"])["totals"]
    line_cost = story["order"].lines.get().cost_total
    assert line_cost == Decimal("80")
    assert totals["theoretical_usage_value"] == Decimal(
        "80.00")  # the ledger and the sales agree


@pytest.mark.django_db
def test_ingredients_that_were_not_counted_are_not_judged(main, org, table, menu, make_user):
    order, _ = orders.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    orders.add_line(order=order, menu_item=menu.pizza, quantity=1)
    orders.send_to_kitchen(order=order)
    today = business_date(main)
    flour = rows_by_name(variance_report(main, today, today))["Flour"]
    assert flour["counted"] is False and flour["unexplained_pct"] is None


@pytest.mark.django_db
def test_a_period_without_activity_is_empty(main, story):
    past = story["today"] - timedelta(days=30)
    report = variance_report(main, past, past + timedelta(days=1))
    assert report["rows"] == []
    assert report["totals"]["theoretical_usage_value"] == Decimal("0.00")


# ---------- the API ----------

def query(branch, today, **overrides):
    params = {"branch": str(branch.public_id),
              "from": today.isoformat(), "to": today.isoformat()}
    params.update(overrides)
    return "?" + "&".join(f"{key}={value}" for key, value in params.items())


@pytest.mark.django_db
def test_the_manager_gets_the_report_with_money_as_strings(api_client, main, story):
    api_client.force_authenticate(user=story["manager"])
    response = api_client.get(URL + query(main, story["today"]))
    assert response.status_code == 200
    body = response.json()
    flour = rows_by_name(body)["Flour"]
    assert flour["unexplained_loss"] == "200.000" and flour["unexplained_loss_value"] == "11.38"
    assert body["totals"]["theoretical_usage_value"] == "80.00"


@pytest.mark.django_db
def test_without_cost_view_the_money_is_removed(api_client, org, main, story):
    role = Role.objects.create(organization=org, name="Analyst")
    RolePermission.objects.create(role=role, codename="analytics.view")
    analyst = User.objects.create_user(
        username="analyst", password="x-Strong-pass-1", organization=org)
    assign_role(user=analyst, role=role, branch=main)
    api_client.force_authenticate(user=analyst)
    body = api_client.get(URL + query(main, story["today"])).json()
    flour = rows_by_name(body)["Flour"]
    # quantities are still visible
    assert flour["unexplained_loss"] == "200.000"
    assert not {"theoretical_usage_value", "waste_value",
                "unexplained_loss_value"} & set(flour)
    assert body["totals"] == {}


@pytest.mark.django_db
def test_the_report_is_for_analysts_of_that_branch_only(api_client, make_user, main, bole, story):
    api_client.force_authenticate(
        user=make_user("keeper2", "Storekeeper", main))
    assert api_client.get(URL + query(main, story["today"])).status_code == 403
    api_client.force_authenticate(user=story["manager"])
    assert api_client.get(URL + query(bole, story["today"])).status_code == 404


@pytest.mark.django_db
def test_report_parameters_are_validated(api_client, main, story):
    api_client.force_authenticate(user=story["manager"])
    today = story["today"]
    assert api_client.get(URL).status_code == 400
    assert api_client.get(
        URL + query(main, today, **{"from": "yesterday"})).status_code == 400
    assert api_client.get(URL + query(main, today, to=(today -
                          timedelta(days=5)).isoformat())).status_code == 400
    assert api_client.get(URL + query(main, today, to=(today +
                          timedelta(days=400)).isoformat())).status_code == 400
    assert api_client.get(
        URL + "?from=2026-12-01&to=2026-12-02&branch=nope").status_code == 400
