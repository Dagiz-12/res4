from decimal import Decimal

import pytest

from apps.catalog.models import Category, MenuItem
from apps.tenancy.models import Organization

URL = "/api/v1/menu-items/"


@pytest.fixture
def mains(org):
    return Category.objects.create(organization=org, name="Mains")


@pytest.fixture
def pizza(org, mains):
    return MenuItem.objects.create(
        organization=org, category=mains, name="Pizza", base_price=Decimal("100.00")
    )


def payload(category, **overrides):
    data = {"name": "Burger", "category": str(
        category.public_id), "base_price": "85.50"}
    data.update(overrides)
    return data


@pytest.mark.django_db
def test_menu_requires_login(api_client):
    assert api_client.get(URL).status_code == 401


@pytest.mark.django_db
def test_any_logged_in_staff_member_can_read_the_menu(api_client, make_user, main, pizza):
    api_client.force_authenticate(user=make_user("waiter", "Waiter", main))
    body = api_client.get(URL).json()
    assert [item["name"] for item in body["results"]] == ["Pizza"]


@pytest.mark.django_db
def test_only_organization_wide_roles_can_edit_the_menu(api_client, make_user, main, mains, pizza):
    for name, role, branch in (("bm", "Branch Manager", main), ("chef", "Chef", main)):
        api_client.force_authenticate(user=make_user(name, role, branch))
        assert api_client.post(URL, payload(
            mains), format="json").status_code == 403
        response = api_client.patch(
            f"{URL}{pizza.public_id}/", {"base_price": "1.00"}, format="json"
        )
        assert response.status_code == 403
    pizza.refresh_from_db()
    assert pizza.base_price == Decimal("100.00")


@pytest.mark.django_db
def test_chain_manager_creates_items_in_their_own_organization(
    api_client, make_user, org, mains
):
    rival = Organization.objects.create(name="Rival", slug="rival")
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    response = api_client.post(
        URL, payload(mains, name="  Burger ", organization=rival.id), format="json"
    )
    assert response.status_code == 201
    created = MenuItem.objects.get(public_id=response.json()["public_id"])
    assert created.organization == org and created.name == "Burger"


@pytest.mark.django_db
def test_invalid_menu_items_are_rejected(api_client, make_user, mains, pizza):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign_category = Category.objects.create(
        organization=rival, name="Theirs")
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    for bad in (
        # duplicate, ignoring case
        payload(mains, name="PIZZA"),
        # negative price
        payload(mains, base_price="-1"),
        # too many decimals
        payload(mains, base_price="10.999"),
        # someone else's category
        payload(foreign_category),
    ):
        assert api_client.post(URL, bad, format="json").status_code == 400


@pytest.mark.django_db
def test_another_organizations_menu_item_returns_404(api_client, make_user):
    rival = Organization.objects.create(name="Rival", slug="rival")
    category = Category.objects.create(organization=rival, name="X")
    foreign = MenuItem.objects.create(
        organization=rival, category=category, name="Secret", base_price=Decimal("5.00")
    )
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    assert api_client.get(f"{URL}{foreign.public_id}/").status_code == 404
