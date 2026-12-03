from decimal import Decimal

import pytest

from apps.accounts.models import User
from apps.accounts.services import assign_role, seed_default_roles
from apps.inventory.models import BranchStock, Ingredient, StockMovement
from apps.inventory.services import receive_stock
from apps.tenancy.models import Branch, Organization

INGREDIENTS = "/api/v1/ingredients/"
STOCK = "/api/v1/stock/"
MOVEMENTS = "/api/v1/stock/movements/"
RECEIVE = "/api/v1/stock/receive/"
PASSWORD = "x-Strong-pass-1"


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Demo Group", slug="demo")


@pytest.fixture
def roles(org):
    return seed_default_roles(org)


@pytest.fixture
def main(org):
    return Branch.objects.create(organization=org, name="Main", code="MAIN")


@pytest.fixture
def bole(org):
    return Branch.objects.create(organization=org, name="Bole", code="BOLE")


@pytest.fixture
def flour(org):
    return Ingredient.objects.create(organization=org, name="Flour", base_unit="g")


def make_user(org, name, role, branch=None):
    user = User.objects.create_user(
        username=name, password=PASSWORD, organization=org)
    assign_role(user=user, role=role, branch=branch)
    return user


@pytest.fixture
def owner(org, roles, main, bole):
    return make_user(org, "owner", roles["Owner"])


@pytest.fixture
def chain(org, roles, main, bole):
    return make_user(org, "chain", roles["Chain Manager"])


@pytest.fixture
def storekeeper(org, roles, main, bole):
    return make_user(org, "store", roles["Storekeeper"], main)


@pytest.fixture
def branch_manager(org, roles, main, bole):
    return make_user(org, "bm", roles["Branch Manager"], main)


@pytest.fixture
def waiter(org, roles, main, bole):
    return make_user(org, "waiter", roles["Waiter"], main)


def as_user(client, user):
    client.force_authenticate(user=user)
    return client


def receipt(branch, ingredient, quantity=1000, cost="0.05"):
    return receive_stock(branch=branch, ingredient=ingredient, quantity=quantity, unit_cost=cost)


# ---------- access ----------

@pytest.mark.django_db
def test_stock_endpoints_require_login(api_client):
    for url in (STOCK, MOVEMENTS, INGREDIENTS):
        assert api_client.get(url).status_code == 401


@pytest.mark.django_db
def test_waiter_has_no_access_to_stock(api_client, waiter):
    client = as_user(api_client, waiter)
    assert client.get(STOCK).status_code == 403
    assert client.get(MOVEMENTS).status_code == 403
    assert client.get(INGREDIENTS).status_code == 403


# ---------- stock levels ----------

@pytest.mark.django_db
def test_storekeeper_sees_only_their_branch(api_client, storekeeper, main, bole, flour):
    receipt(main, flour)
    receipt(bole, flour)
    rows = as_user(api_client, storekeeper).get(STOCK).json()["results"]
    assert [row["branch"] for row in rows] == [str(main.public_id)]


@pytest.mark.django_db
def test_costs_are_hidden_without_cost_view(api_client, storekeeper, branch_manager, main, flour):
    receipt(main, flour)
    plain = as_user(api_client, storekeeper).get(STOCK).json()["results"][0]
    assert plain["quantity"] == "1000.000"
    assert "avg_cost" not in plain and "stock_value" not in plain

    api_client.force_authenticate(user=None)
    rich = as_user(api_client, branch_manager).get(STOCK).json()["results"][0]
    assert Decimal(rich["avg_cost"]) == Decimal("0.05")
    assert rich["stock_value"] == "50.00"


@pytest.mark.django_db
def test_branch_filter_must_be_a_uuid(api_client, owner):
    assert as_user(api_client, owner).get(
        f"{STOCK}?branch=not-a-uuid").status_code == 400


@pytest.mark.django_db
def test_another_organizations_stock_is_never_visible(api_client, owner, flour, main):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign_branch = Branch.objects.create(
        organization=rival, name="X", code="X")
    foreign_item = Ingredient.objects.create(
        organization=rival, name="Sugar", base_unit="g")
    receipt(foreign_branch, foreign_item)
    assert as_user(api_client, owner).get(STOCK).json()["results"] == []


# ---------- receiving ----------

def receive_payload(branch, ingredient, **overrides):
    payload = {
        "branch": str(branch.public_id), "ingredient": str(ingredient.public_id),
        "quantity": "2", "unit": "kg", "unit_cost": "90", "reference": "INV-1001",
    }
    payload.update(overrides)
    return payload


@pytest.mark.django_db
def test_storekeeper_receives_stock_in_kilograms(api_client, storekeeper, main, flour):
    response = as_user(api_client, storekeeper).post(
        RECEIVE, receive_payload(main, flour), format="json"
    )
    assert response.status_code == 201
    body = response.json()
    assert Decimal(body["quantity_delta"]) == Decimal("2000")
    assert "unit_cost" not in body  # storekeeper lacks cost.view
    stock = BranchStock.objects.get(branch=main, ingredient=flour)
    assert stock.quantity == Decimal("2000")
    assert stock.avg_cost == Decimal("0.09")
    movement = StockMovement.objects.get()
    assert (movement.reference_type, movement.reference_id) == (
        "invoice", "INV-1001")
    assert movement.created_by == storekeeper


@pytest.mark.django_db
def test_cannot_receive_into_a_branch_you_do_not_work_at(api_client, storekeeper, bole, flour):
    response = as_user(api_client, storekeeper).post(
        RECEIVE, receive_payload(bole, flour), format="json"
    )
    assert response.status_code == 400
    assert "branch" in response.json()
    assert StockMovement.objects.count() == 0


@pytest.mark.django_db
def test_cannot_receive_another_organizations_ingredient(api_client, storekeeper, main):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Ingredient.objects.create(
        organization=rival, name="Sugar", base_unit="g")
    response = as_user(api_client, storekeeper).post(
        RECEIVE, receive_payload(main, foreign), format="json"
    )
    assert response.status_code == 400
    assert "ingredient" in response.json()


@pytest.mark.django_db
@pytest.mark.parametrize("overrides", [
    {"quantity": "0"}, {"quantity": "-5"}, {"quantity": "1.2345"},
    {"unit_cost": "-1"}, {"unit": "l"},  # litres cannot convert to grams
])
def test_invalid_receipts_are_rejected(api_client, storekeeper, main, flour, overrides):
    response = as_user(api_client, storekeeper).post(
        RECEIVE, receive_payload(main, flour, **overrides), format="json"
    )
    assert response.status_code == 400
    assert StockMovement.objects.count() == 0


@pytest.mark.django_db
def test_waiter_cannot_receive_stock(api_client, waiter, main, flour):
    response = as_user(api_client, waiter).post(
        RECEIVE, receive_payload(main, flour), format="json")
    assert response.status_code == 403


# ---------- ledger ----------

@pytest.mark.django_db
def test_ledger_lists_newest_first_and_is_scoped(api_client, storekeeper, main, bole, flour):
    receipt(main, flour, 1000)
    receipt(main, flour, 500)
    receipt(bole, flour, 700)
    body = as_user(api_client, storekeeper).get(MOVEMENTS).json()
    assert [Decimal(row["balance_after"])
            for row in body["results"]] == [1500, 1000]
    assert "next" in body  # cursor pagination


@pytest.mark.django_db
def test_ledger_filters_validate_their_input(api_client, owner):
    client = as_user(api_client, owner)
    assert client.get(f"{MOVEMENTS}?movement_type=bogus").status_code == 400
    assert client.get(f"{MOVEMENTS}?ingredient=nope").status_code == 400


# ---------- ingredients ----------

@pytest.mark.django_db
def test_branch_scoped_storekeeper_can_read_ingredients(api_client, storekeeper, flour):
    client = as_user(api_client, storekeeper)
    assert client.get(INGREDIENTS).json()["results"][0]["name"] == "Flour"
    assert client.get(f"{INGREDIENTS}{flour.public_id}/").status_code == 200


@pytest.mark.django_db
def test_storekeeper_cannot_create_ingredients(api_client, storekeeper):
    response = as_user(api_client, storekeeper).post(
        INGREDIENTS, {"name": "Sugar", "base_unit": "g"}, format="json"
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_chain_manager_creates_ingredients_in_their_own_organization(api_client, chain, org):
    rival = Organization.objects.create(name="Rival", slug="rival")
    response = as_user(api_client, chain).post(
        INGREDIENTS, {"name": " Sugar ", "base_unit": "g", "organization": rival.id}, format="json"
    )
    assert response.status_code == 201
    created = Ingredient.objects.get(public_id=response.json()["public_id"])
    assert created.organization == org and created.name == "Sugar"


@pytest.mark.django_db
def test_duplicate_ingredient_names_are_rejected_ignoring_case(api_client, chain, flour):
    response = as_user(api_client, chain).post(
        INGREDIENTS, {"name": "FLOUR", "base_unit": "g"}, format="json"
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_base_unit_is_locked_once_stock_has_moved(api_client, chain, main, flour):
    client = as_user(api_client, chain)
    url = f"{INGREDIENTS}{flour.public_id}/"
    assert client.patch(url, {"base_unit": "ml"},
                        format="json").status_code == 200  # no history yet
    receipt(main, flour)
    assert client.patch(url, {"base_unit": "g"},
                        format="json").status_code == 400


@pytest.mark.django_db
def test_another_organizations_ingredient_returns_404(api_client, owner):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Ingredient.objects.create(
        organization=rival, name="Sugar", base_unit="g")
    assert as_user(api_client, owner).get(
        f"{INGREDIENTS}{foreign.public_id}/").status_code == 404
