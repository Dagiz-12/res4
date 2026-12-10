from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

import pytest
from django.db import connection

from apps.procurement import services
from apps.procurement.models import Supplier
from apps.procurement.reports import best_prices, price_drift, supplier_scorecards
from apps.tenancy.business_day import business_date
from apps.tenancy.models import Branch


def backdate_prices(days):
    """Make every existing price older. The table is append-only through the ORM,
    so the test goes around it with SQL."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE procurement_supplierprice SET created_at = created_at - interval '{int(days)} days'")


def window():
    today = datetime.now(dt_timezone.utc).date()
    return today - timedelta(days=1), today + timedelta(days=1)


def got(item, packs, price):
    return {"supplier_item": item, "packs": packs, "unit_price": price}


# ---------- price drift ----------

@pytest.mark.django_db
def test_drift_compares_the_price_before_the_period_with_the_price_at_its_end(
    org, supplier, sack, eggs, owner
):
    backdate_prices(5)
    services.set_price(supplier_item=sack, price="2600", actor=owner)
    report = price_drift(org, *window())
    assert [row["ingredient_name"]
            for row in report["rows"]] == ["Flour"]  # eggs did not move
    flour = report["rows"][0]
    assert (flour["price_at_start"], flour["price_at_end"], flour["change_amount"]) == (
        Decimal("2500.00"), Decimal("2600.00"), Decimal("100.00"),
    )
    assert (flour["change_pct"], flour["status"],
            flour["price_changes"]) == (Decimal("0.0400"), "up", 1)
    assert flour["cost_per_base_unit_end"] == Decimal("0.052000")
    assert report["summary"] == {"increased": 1,
                                 "decreased": 0, "unchanged": 1, "new": 0}
    everything = price_drift(org, *window(), include_unchanged=True)
    assert {row["ingredient_name"]
            for row in everything["rows"]} == {"Flour", "Eggs"}


@pytest.mark.django_db
def test_drift_reports_decreases_new_items_and_orders_by_size(org, supplier, sack, eggs, owner, menu):
    backdate_prices(5)
    services.set_price(supplier_item=sack, price="2600", actor=owner)
    services.set_price(supplier_item=eggs, price="400",
                       actor=owner)  # 450 to 400
    services.add_supplier_item(
        supplier=supplier, ingredient=menu.cheese, pack_quantity=5, pack_unit="kg", price="1500", actor=owner
    )
    rows = price_drift(org, *window())["rows"]
    assert [(row["ingredient_name"], row["status"]) for row in rows] == [
        ("Eggs", "down"), ("Flour", "up"), ("Cheese", "new"),
    ]
    assert rows[0]["change_pct"] == Decimal("-0.1111")
    assert (rows[2]["price_at_start"], rows[2]["change_pct"]) == (None, None)


@pytest.mark.django_db
def test_a_period_before_any_price_existed_is_empty(org, supplier, sack):
    backdate_prices(5)
    start = datetime.now(dt_timezone.utc).date() - timedelta(days=40)
    report = price_drift(org, start, start + timedelta(days=2))
    assert report["rows"] == [] and report["summary"]["new"] == 0


# ---------- cheapest supplier ----------

@pytest.mark.django_db
def test_offers_are_compared_per_gram_not_per_pack(org, supplier, sack, eggs, owner, menu):
    other = Supplier.objects.create(organization=org, name="Bole Grains")
    services.add_supplier_item(
        supplier=other, ingredient=menu.flour, pack_quantity=10, pack_unit="kg", price="550", actor=owner
    )
    rows = {row["ingredient_name"]: row for row in best_prices(org)["rows"]}
    flour = rows["Flour"]
    assert flour["comparable"] is True
    assert [(o["supplier_name"], o["cost_per_base_unit"], o["premium_pct"]) for o in flour["offers"]] == [
        ("Abebe Mills", Decimal("0.050000"), Decimal("0.0000")),
        ("Bole Grains", Decimal("0.055000"), Decimal(
            "0.1000")),  # a cheaper pack, a dearer gram
    ]
    assert rows["Eggs"]["comparable"] is False

    other.is_active = False
    other.save()
    # inactive suppliers are not offered
    assert len(best_prices(org)["rows"][1]["offers"]) == 1


# ---------- scorecards ----------

def short_delivery(main, supplier, sack, keeper, expected_at=None):
    order = services.create_purchase_order(
        branch=main, supplier=supplier, actor=keeper, expected_at=expected_at,
        lines=[{"supplier_item": sack, "packs": 4}],
    )
    order = services.place_order(purchase_order=order, actor=keeper)
    services.receive_goods(
        branch=main, supplier=supplier, purchase_order=order, lines=[got(sack, 3, "2600")], actor=keeper
    )
    services.close_purchase_order(
        purchase_order=order, reason="The rest is not coming", actor=keeper)
    return order


@pytest.mark.django_db
def test_the_scorecard_measures_price_accuracy_fill_rate_and_speed(org, main, supplier, sack, keeper):
    short_delivery(main, supplier, sack, keeper,
                   expected_at=business_date(main))
    today = business_date(main)
    report = supplier_scorecards(
        org, Branch.objects.filter(
            pk=main.pk), today - timedelta(days=1), today + timedelta(days=1)
    )
    assert len(report["rows"]) == 1
    row = report["rows"][0]
    assert (row["supplier_name"], row["deliveries"], row["spend"]) == (
        "Abebe Mills", 1, Decimal("7800.00"))
    assert (row["price_lines_checked"], row["price_lines_above_quote"], row["overcharge_total"]) == (
        # invoiced 2600 against a 2500 quote, on 3 packs
        1, 1, Decimal("300.00"),
    )
    assert row["price_accuracy"] == Decimal("0.0000")
    assert (row["ordered_packs"], row["filled_packs"], row["fill_rate"]) == (
        Decimal("4.000"), Decimal("3.000"), Decimal("0.7500"),
    )
    assert row["orders_timed"] == 1 and row["on_time_rate"] == Decimal(
        "1.0000")
    assert Decimal(0) <= row["avg_lead_time_hours"] < Decimal(1)


@pytest.mark.django_db
def test_over_delivery_does_not_hide_a_shortfall_and_unfinished_orders_are_not_judged(
    org, main, supplier, sack, eggs, keeper
):
    today = business_date(main)
    wide = (today - timedelta(days=1), today + timedelta(days=1))
    branches = Branch.objects.filter(pk=main.pk)
    order = services.create_purchase_order(
        branch=main, supplier=supplier, actor=keeper,
        lines=[{"supplier_item": sack, "packs": 2},
               {"supplier_item": eggs, "packs": 2}],
    )
    order = services.place_order(purchase_order=order, actor=keeper)
    services.receive_goods(
        branch=main, supplier=supplier, purchase_order=order,
        # five sacks for two ordered, and no eggs at all
        lines=[got(sack, 5, "2500")],
        actor=keeper,
    )
    row = supplier_scorecards(org, branches, *wide)["rows"][0]
    assert row["fill_rate"] is None and row["price_accuracy"] == Decimal(
        "1.0000")  # still open: not judged

    services.close_purchase_order(
        purchase_order=order, reason="No eggs this week", actor=keeper)
    row = supplier_scorecards(org, branches, *wide)["rows"][0]
    assert (row["ordered_packs"], row["filled_packs"], row["fill_rate"]) == (
        # the extra sacks do not offset the missing eggs
        Decimal("4.000"), Decimal("2.000"), Decimal("0.5000"),
    )
    assert row["on_time_rate"] is None  # no promised date was set


@pytest.mark.django_db
def test_suppliers_with_no_activity_do_not_appear(org, main, supplier, sack):
    today = business_date(main)
    report = supplier_scorecards(
        org, Branch.objects.filter(pk=main.pk), today, today)
    assert report["rows"] == []
