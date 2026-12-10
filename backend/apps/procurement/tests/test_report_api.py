from datetime import datetime, timedelta, timezone as dt_timezone

import pytest

from apps.tenancy.business_day import business_date

from .test_reports import backdate_prices, short_delivery

DRIFT = "/api/v1/reports/price-drift/"
BEST = "/api/v1/reports/best-prices/"
SCORE = "/api/v1/reports/supplier-scorecards/"


def span(**overrides):
    today = datetime.now(dt_timezone.utc).date()
    params = {"from": (today - timedelta(days=1)).isoformat(),
              "to": (today + timedelta(days=1)).isoformat()}
    params.update(overrides)
    return "?" + "&".join(f"{key}={value}" for key, value in params.items())


@pytest.mark.django_db
def test_reports_are_for_people_who_may_see_supplier_prices(api_client, make_user, main):
    assert api_client.get(DRIFT + span()).status_code == 401
    for name, role in (("w1", "Waiter"), ("c1", "Chef"), ("cash", "Cashier")):
        api_client.force_authenticate(user=make_user(name, role, main))
        for url in (DRIFT + span(), BEST, SCORE + span()):
            assert api_client.get(url).status_code == 403


@pytest.mark.django_db
def test_the_price_drift_endpoint_returns_money_as_strings(api_client, manager, supplier, sack, owner):
    from apps.procurement import services

    backdate_prices(5)
    services.set_price(supplier_item=sack, price="2600", actor=owner)
    api_client.force_authenticate(user=manager)
    body = api_client.get(DRIFT + span()).json()
    flour = body["rows"][0]
    assert (flour["price_at_start"], flour["price_at_end"], flour["change_pct"], flour["status"]) == (
        "2500.00", "2600.00", "0.0400", "up",
    )
    assert body["summary"]["increased"] == 1
    assert api_client.get(
        DRIFT + span(include_unchanged="true")).json()["rows"]
    assert api_client.get(DRIFT).status_code == 400
    assert api_client.get(DRIFT + span(**{"from": "soon"})).status_code == 400
    assert api_client.get(DRIFT + span(to="2000-01-01")).status_code == 400


@pytest.mark.django_db
def test_the_best_price_endpoint_ranks_offers_and_validates_the_filter(
    api_client, manager, supplier, sack, menu
):
    api_client.force_authenticate(user=manager)
    rows = api_client.get(BEST).json()["rows"]
    assert rows[0]["ingredient_name"] == "Flour"
    assert rows[0]["offers"][0]["cost_per_base_unit"] == "0.050000"
    filtered = api_client.get(
        f"{BEST}?ingredient={menu.flour.public_id}").json()["rows"]
    assert [row["ingredient_name"] for row in filtered] == ["Flour"]
    assert api_client.get(f"{BEST}?ingredient=nope").status_code == 400


@pytest.mark.django_db
def test_scorecards_cover_only_the_branches_you_may_view(
    api_client, manager, make_user, main, bole, supplier, sack, keeper
):
    short_delivery(main, supplier, sack, keeper)
    api_client.force_authenticate(user=manager)
    rows = api_client.get(SCORE + span()).json()["rows"]
    assert [(row["supplier_name"], row["spend"], row["fill_rate"]) for row in rows] == [
        ("Abebe Mills", "7800.00", "0.7500"),
    ]
    api_client.force_authenticate(
        user=make_user("bm2", "Branch Manager", bole))
    assert api_client.get(SCORE + span()).json()["rows"] == []
