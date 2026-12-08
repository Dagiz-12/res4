import pytest

from apps.audit.models import AuditEntry
from apps.catalog.models import BranchMenuItem
from apps.catalog.pricing import effective_price


def url(item):
    return f"/api/v1/menu-items/{item.public_id}/branch-price/"


def body(branch, price="115", expected="100.00", reason="Cost increase"):
    return {"branch": str(branch.public_id), "price": price, "expected_current_price": expected, "reason": reason}


@pytest.mark.django_db
def test_a_chain_manager_sets_one_branchs_price_and_it_is_audited(
    api_client, make_user, main, bole, menu
):
    chain = make_user("chain", "Chain Manager")
    api_client.force_authenticate(user=chain)
    response = api_client.post(url(menu.pizza), body(main), format="json")
    assert response.status_code == 200
    assert (response.json()["previous_price"],
            response.json()["price"]) == ("100.00", "115.00")
    assert str(effective_price(menu.pizza, main)) == "115.00"
    # other branches are untouched
    assert str(effective_price(menu.pizza, bole)) == "100.00"

    entry = AuditEntry.objects.get(action="menu_price.changed")
    assert entry.actor == chain and entry.branch == main
    assert entry.before == {"price": "100.00"}
    assert entry.after == {"price": "115.00", "reason": "Cost increase"}

    again = api_client.post(url(menu.pizza), body(
        main, price="130", expected="115.00"), format="json")
    assert again.status_code == 200 and str(
        effective_price(menu.pizza, main)) == "130.00"


@pytest.mark.django_db
def test_a_stale_or_pointless_request_is_refused_and_leaves_nothing_behind(
    api_client, make_user, main, menu
):
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    stale = api_client.post(url(menu.pizza), body(
        main, expected="90.00"), format="json")
    assert stale.status_code == 400 and "changed" in str(stale.json())
    same = api_client.post(url(menu.pizza), body(
        main, price="100"), format="json")
    assert same.status_code == 400
    assert BranchMenuItem.objects.count() == 0 and AuditEntry.objects.filter(
        action="menu_price.changed").count() == 0


@pytest.mark.django_db
def test_only_roles_with_menu_edit_can_change_prices(api_client, make_user, main, menu):
    for name, role in (("bm", "Branch Manager"), ("chef", "Chef"), ("waiter", "Waiter")):
        api_client.force_authenticate(user=make_user(name, role, main))
        assert api_client.post(url(menu.pizza), body(
            main), format="json").status_code == 403


@pytest.mark.django_db
def test_menu_edit_is_limited_to_the_branches_it_was_granted_for(
    api_client, make_user, main, bole, menu
):
    api_client.force_authenticate(user=make_user(
        "scoped", "Owner", main))  # Owner, but only at Main
    assert api_client.post(url(menu.pizza), body(
        main), format="json").status_code == 200
    assert api_client.post(url(menu.pizza), body(
        bole), format="json").status_code == 400


@pytest.mark.django_db
def test_invalid_prices_and_unknown_items_are_rejected(api_client, make_user, main, menu):
    from apps.tenancy.models import Organization
    from apps.catalog.models import Category, MenuItem
    from decimal import Decimal

    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    for bad in (
        body(main, price="-5"), body(main, price="10.555"), body(main,
                                                                 reason=""), body(main, reason="  "),
    ):
        assert api_client.post(url(menu.pizza), bad,
                               format="json").status_code == 400
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = MenuItem.objects.create(
        organization=rival, category=Category.objects.create(
            organization=rival, name="X"),
        name="Theirs", base_price=Decimal("5.00"),
    )
    assert api_client.post(url(foreign), body(
        main), format="json").status_code == 404
