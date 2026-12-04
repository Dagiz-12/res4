from decimal import Decimal

import pytest

from apps.catalog.models import Category, MenuItem
from apps.inventory.models import Ingredient
from apps.inventory.services import receive_stock
from apps.recipes.models import Recipe
from apps.recipes.services import create_recipe_version
from apps.tenancy.models import Organization


def url(item):
    return f"/api/v1/menu-items/{item.public_id}/recipe/"


@pytest.fixture
def pizza(org):
    category = Category.objects.create(organization=org, name="Mains")
    return MenuItem.objects.create(
        organization=org, category=category, name="Pizza", base_price=Decimal("100.00")
    )


@pytest.fixture
def flour(org):
    return Ingredient.objects.create(organization=org, name="Flour", base_unit="g")


@pytest.fixture
def cheese(org):
    return Ingredient.objects.create(organization=org, name="Cheese", base_unit="g")


@pytest.fixture
def recipe(main, pizza, flour, cheese):
    receive_stock(branch=main, ingredient=flour,
                  quantity=10000, unit_cost="0.05")
    receive_stock(branch=main, ingredient=cheese,
                  quantity=10000, unit_cost="0.30")
    return create_recipe_version(
        menu_item=pizza,
        lines=[{"ingredient": flour, "quantity": 200},
               {"ingredient": cheese, "quantity": 100}],
    )


def new_version_payload(flour, **overrides):
    payload = {"yield_portions": "1", "lines": [
        {"ingredient": str(flour.public_id), "quantity": "0.25", "unit": "kg"}]}
    payload.update(overrides)
    return payload


@pytest.mark.django_db
def test_recipe_requires_login(api_client, pizza, recipe):
    assert api_client.get(url(pizza)).status_code == 401


@pytest.mark.django_db
def test_roles_without_recipe_view_are_refused(api_client, make_user, main, pizza, recipe):
    for name, role in (("waiter", "Waiter"), ("store", "Storekeeper"), ("cash", "Cashier")):
        api_client.force_authenticate(user=make_user(name, role, main))
        assert api_client.get(url(pizza)).status_code == 403


@pytest.mark.django_db
def test_chef_can_read_the_recipe_but_never_sees_costs(api_client, make_user, main, pizza, recipe):
    api_client.force_authenticate(user=make_user("chef", "Chef", main))
    response = api_client.get(f"{url(pizza)}?branch={main.public_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 1
    assert {line["ingredient_name"]
            for line in body["lines"]} == {"Flour", "Cheese"}
    assert body["costing"] is None


@pytest.mark.django_db
def test_chef_cannot_change_a_recipe(api_client, make_user, main, pizza, flour, recipe):
    api_client.force_authenticate(user=make_user("chef", "Chef", main))
    response = api_client.post(
        url(pizza), new_version_payload(flour), format="json")
    assert response.status_code == 403
    assert Recipe.objects.count() == 1


@pytest.mark.django_db
def test_branch_manager_sees_costing_only_for_their_branch(
    api_client, make_user, main, bole, pizza, recipe
):
    api_client.force_authenticate(user=make_user("bm", "Branch Manager", main))
    own = api_client.get(f"{url(pizza)}?branch={main.public_id}").json()[
        "costing"]
    assert Decimal(own["cost_per_portion"]) == Decimal("40")
    assert own["complete"] is True
    assert own["margin_pct"] == "0.5400"
    other = api_client.get(f"{url(pizza)}?branch={bole.public_id}").json()[
        "costing"]
    assert other is None


@pytest.mark.django_db
def test_branch_manager_cannot_change_a_recipe(api_client, make_user, main, pizza, flour, recipe):
    api_client.force_authenticate(user=make_user("bm", "Branch Manager", main))
    assert api_client.post(url(pizza), new_version_payload(
        flour), format="json").status_code == 403


@pytest.mark.django_db
def test_chain_manager_saves_a_new_version_with_unit_conversion(
    api_client, make_user, pizza, flour, recipe
):
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    response = api_client.post(
        url(pizza), new_version_payload(flour), format="json")
    assert response.status_code == 201
    body = response.json()
    assert body["version"] == 2
    assert body["lines"][0]["quantity"] == "250.000"  # 0.25 kg stored as grams
    assert Recipe.objects.filter(menu_item=pizza).count() == 2


@pytest.mark.django_db
def test_invalid_recipes_return_400_and_create_no_version(
    api_client, make_user, org, pizza, flour, recipe
):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Ingredient.objects.create(
        organization=rival, name="Sugar", base_unit="g")
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    flour_id = str(flour.public_id)
    bad_payloads = [
        {"lines": []},
        {"lines": [{"ingredient": flour_id, "quantity": "1"},
                   {"ingredient": flour_id, "quantity": "2"}]},
        {"lines": [{"ingredient": str(foreign.public_id), "quantity": "1"}]},
        {"lines": [{"ingredient": flour_id, "quantity": "1", "waste_pct": "100"}]},
        {"lines": [{"ingredient": flour_id, "quantity": "1", "unit": "l"}]},
        {"lines": [{"ingredient": flour_id, "quantity": "-5"}]},
    ]
    for payload in bad_payloads:
        assert api_client.post(url(pizza), payload,
                               format="json").status_code == 400
    assert Recipe.objects.count() == 1


@pytest.mark.django_db
def test_a_menu_item_without_a_recipe_returns_404(api_client, make_user, pizza):
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    assert api_client.get(url(pizza)).status_code == 404


@pytest.mark.django_db
def test_another_organizations_menu_item_is_invisible(api_client, make_user):
    rival = Organization.objects.create(name="Rival", slug="rival")
    category = Category.objects.create(organization=rival, name="X")
    foreign = MenuItem.objects.create(
        organization=rival, category=category, name="Secret Dish", base_price=Decimal("10.00")
    )
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    assert api_client.get(url(foreign)).status_code == 404
