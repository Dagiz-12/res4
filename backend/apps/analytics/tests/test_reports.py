from datetime import timedelta
from decimal import Decimal

import pytest

from apps.analytics.reports import item_performance, sales_summary
from apps.orders import services as orders
from apps.payments import services as payments

from .helpers import add_dish, by_name, sell


# ---------- item performance ----------

@pytest.mark.django_db
def test_items_are_ranked_by_revenue_and_classified(main, today, full_menu):
    report = item_performance(main, today, today)
    rows = by_name(report)
    assert [row["name"] for row in report["items"]] == [
        "Burger", "Steak", "Fries", "Soup"]

    # 25 units across 4 items: popular means >= 17.5% of units. Average margin is 1530 / 25 = 61.20.
    assert {name: row["classification"] for name, row in rows.items()} == {
        "Burger": "star", "Fries": "plowhorse", "Steak": "puzzle", "Soup": "dog",
    }
    assert report["menu_engineering"] == {
        "classified_items": 4,
        "popularity_share_threshold": Decimal("0.1750"),
        "average_unit_margin": Decimal("61.20"),
    }
    burger = rows["Burger"]
    assert (burger["units"], burger["net_revenue"], burger["unit_cost"]) == (
        10, Decimal("1000.00"), Decimal("20"))
    assert (burger["unit_margin"], burger["food_cost_pct"]) == (
        Decimal("80.00"), Decimal("0.2000"))
    assert report["totals"]["margin"] == Decimal("1530.00")
    assert report["totals"]["food_cost_pct"] == Decimal("0.2273")  # 450 / 1980


@pytest.mark.django_db
def test_the_item_sold_below_cost_is_the_loss_maker(main, today, full_menu):
    rows = by_name(item_performance(main, today, today))
    assert rows["Soup"]["margin"] == Decimal("-10.00")
    assert [name for name, row in rows.items() if row["loss_making"]] == [
        "Soup"]
    assert [name for name, row in rows.items() if row["above_target"]] == [
        "Soup"]  # default target 35%


@pytest.mark.django_db
def test_the_food_cost_target_is_a_branch_setting(main, today, full_menu):
    main.settings = {"target_food_cost_pct": "0.30"}
    main.save()
    report = item_performance(main, today, today)
    flagged = {name for name, row in by_name(
        report).items() if row["above_target"]}
    assert flagged == {"Fries", "Soup"}  # Fries runs at 33.3%
    assert report["target_food_cost_pct"] == Decimal("0.30")
    # nonsense falls back to the default
    main.settings = {"target_food_cost_pct": "banana"}
    assert item_performance(main, today, today)[
        "target_food_cost_pct"] == Decimal("0.35")


@pytest.mark.django_db
def test_an_item_with_unknown_cost_is_flagged_and_left_out_of_classification(
    org, main, table, menu, today, full_menu
):
    water = add_dish(org, menu, "Water", "20")  # no recipe, so no known cost
    sell(main, table, water, 3)
    report = item_performance(main, today, today)
    row = by_name(report)["Water"]
    assert row["cost_complete"] is False and row["classification"] is None
    assert row["loss_making"] is False and row["above_target"] is False
    assert report["totals"]["cost_complete"] is False
    # the other four are unaffected
    assert report["menu_engineering"]["classified_items"] == 4


@pytest.mark.django_db
def test_too_few_items_are_not_classified(org, main, table, menu, today):
    sell(main, table, menu.pizza, 2)
    sell(main, table, add_dish(org, menu, "Burger", "100", 400), 1)
    report = item_performance(main, today, today)
    assert all(row["classification"] is None for row in report["items"])
    assert report["menu_engineering"]["classified_items"] == 2
    assert report["menu_engineering"]["average_unit_margin"] is None


@pytest.mark.django_db
def test_voided_items_and_unpaid_held_orders_are_not_sales_until_paid(
    main, today, menu, kitchen_order, make_user
):
    manager = make_user("bm", "Branch Manager", main)
    cashier = make_user("cashier", "Cashier", main)
    first_line = kitchen_order.lines.order_by("id").first()
    request = orders.request_void(
        order=kitchen_order, line=first_line, reason="Wrong dish", actor=manager)
    orders.approve_void(request=request, disposition="not_made", actor=manager)

    def pizza():
        return by_name(item_performance(main, today, today))["Pizza"]

    assert pizza()["units"] == 1  # two were ordered, one voided

    held, _ = orders.open_order(branch=main, actor=cashier, channel="takeaway")
    orders.add_line(order=held, menu_item=menu.pizza, quantity=1)
    held = orders.send_to_kitchen(order=held, actor=cashier)
    assert held.status == "awaiting_payment"
    assert pizza()["units"] == 1  # not a sale yet

    payments.open_drawer(branch=main, cashier=cashier, opening_float="0")
    payments.record_payment(order=held, method="cash",
                            amount="100", actor=cashier)
    # 200 of tax-inclusive sales at 15% tax is 173.91 of revenue. (The daily summary adds
    # per-order rounded figures and can differ from this by a cent; both are right.)
    assert (pizza()["units"], pizza()["net_revenue"]) == (2, Decimal("173.91"))


@pytest.mark.django_db
def test_a_period_without_sales_is_empty(main, today):
    assert item_performance(main, today, today)["items"] == []


# ---------- daily sales ----------

@pytest.mark.django_db
def test_the_daily_summary_counts_sales_voids_cancellations_and_cash(
    main, table, menu, today, kitchen_order, make_user
):
    manager = make_user("bm", "Branch Manager", main)
    cashier = make_user("cashier", "Cashier", main)
    payments.open_drawer(branch=main, cashier=cashier, opening_float="0")
    payments.open_drawer(branch=main, cashier=manager, opening_float="500")

    payments.record_payment(order=kitchen_order,
                            method="cash", amount="200", actor=cashier)
    line = kitchen_order.lines.order_by("id").first()
    request = orders.request_void(
        order=kitchen_order, line=line, reason="Wrong dish", actor=manager)
    orders.approve_void(request=request, disposition="not_made",
                        actor=manager)  # order drops to 100
    payments.issue_refund(
        order=kitchen_order, method="cash", amount="100", reason="Item voided", actor=manager
    )
    sell(main, table, menu.pizza, 1)  # a second order, 100
    gone, _ = orders.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    orders.add_line(order=gone, menu_item=menu.pizza, quantity=1)
    orders.cancel_order(order=gone, reason="Guest left")

    report = sales_summary(main, today, today)
    day = report["days"][0]
    assert day["date"] == today and (
        day["orders"], day["cancelled_orders"]) == (2, 1)
    assert (day["gross_sales"], day["tax"], day["net_sales"]) == (
        Decimal("200.00"), Decimal("26.08"), Decimal("173.92"),
    )
    assert day["average_check"] == Decimal("100.00")
    assert (day["voided_items"], day["voided_value"]) == (1, Decimal("100.00"))
    assert (day["cogs"], day["gross_margin"], day["food_cost_pct"]) == (
        Decimal("80.00"), Decimal("93.92"), Decimal("0.4600"),
    )
    assert day["cost_incomplete_lines"] == 0
    assert report["totals"]["orders"] == 2 and report["totals"]["net_sales"] == Decimal(
        "173.92")
    assert report["by_channel"] == {"waiter": {
        "orders": 2, "net_sales": Decimal("173.92")}}
    assert report["takings"] == [
        {
            "date": today, "method": "cash", "received": Decimal("200.00"),
            "refunded": Decimal("100.00"), "net": Decimal("100.00"),
        }
    ]


@pytest.mark.django_db
def test_empty_days_appear_as_zeros_and_other_days_stay_separate(main, today, kitchen_order):
    report = sales_summary(main, today - timedelta(days=2), today)
    assert [day["date"] for day in report["days"]] == [
        today - timedelta(days=2), today - timedelta(days=1), today,
    ]
    quiet = report["days"][0]
    assert (quiet["orders"], quiet["gross_sales"],
            quiet["average_check"]) == (0, Decimal("0.00"), None)
    assert quiet["food_cost_pct"] is None
    assert report["days"][2]["orders"] == 1 and report["totals"]["orders"] == 1


@pytest.mark.django_db
def test_sales_with_unknown_costs_are_flagged(org, main, table, menu, today):
    sell(main, table, add_dish(org, menu, "Water", "20"), 1)
    day = sales_summary(main, today, today)["days"][0]
    assert day["cost_incomplete_lines"] == 1 and day["orders"] == 1


@pytest.mark.django_db
def test_held_pay_first_orders_count_once_paid(main, today, menu, make_user):
    cashier = make_user("cashier", "Cashier", main)
    payments.open_drawer(branch=main, cashier=cashier, opening_float="0")
    held, _ = orders.open_order(branch=main, actor=cashier, channel="takeaway")
    orders.add_line(order=held, menu_item=menu.pizza, quantity=1)
    orders.send_to_kitchen(order=held, actor=cashier)
    assert sales_summary(main, today, today)["days"][0]["orders"] == 0
    payments.record_payment(order=held, method="cash",
                            amount="100", actor=cashier)
    assert sales_summary(main, today, today)["days"][0]["orders"] == 1
