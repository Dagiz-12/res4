import pytest
from django.core.cache import cache
from rest_framework.test import APIClient


@pytest.fixture(autouse=True)
def _clear_cache():
    # Throttle counters live in the cache; don't let one test throttle the next.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def api_client():
    return APIClient()


PASSWORD = "x-Strong-pass-1"


@pytest.fixture
def org(db):
    from apps.tenancy.models import Organization
    return Organization.objects.create(name="Demo Group", slug="demo")


@pytest.fixture
def roles(org):
    from apps.accounts.services import seed_default_roles
    return seed_default_roles(org)


@pytest.fixture
def main(org):
    from apps.tenancy.models import Branch
    return Branch.objects.create(organization=org, name="Main", code="MAIN")


@pytest.fixture
def bole(org):
    from apps.tenancy.models import Branch
    return Branch.objects.create(organization=org, name="Bole", code="BOLE")


@pytest.fixture
def make_user(org, roles):
    from apps.accounts.models import User
    from apps.accounts.services import assign_role

    def _make(username, role_name, branch=None):
        user = User.objects.create_user(
            username=username, password=PASSWORD, organization=org)
        assign_role(user=user, role=roles[role_name], branch=branch)
        return user

    return _make


@pytest.fixture
def menu(org, main):
    from decimal import Decimal
    from types import SimpleNamespace

    from apps.catalog.models import Category, MenuItem
    from apps.inventory.models import Ingredient
    from apps.inventory.services import receive_stock
    from apps.recipes.services import create_recipe_version

    category = Category.objects.create(organization=org, name="Mains")
    pizza = MenuItem.objects.create(
        organization=org, category=category, name="Pizza", base_price=Decimal("100.00")
    )
    flour = Ingredient.objects.create(
        organization=org, name="Flour", base_unit="g")
    cheese = Ingredient.objects.create(
        organization=org, name="Cheese", base_unit="g")
    receive_stock(branch=main, ingredient=flour,
                  quantity=10000, unit_cost="0.05")
    receive_stock(branch=main, ingredient=cheese,
                  quantity=10000, unit_cost="0.30")
    create_recipe_version(
        menu_item=pizza,
        lines=[{"ingredient": flour, "quantity": 200},
               {"ingredient": cheese, "quantity": 100}],
    )
    return SimpleNamespace(category=category, pizza=pizza, flour=flour, cheese=cheese)


@pytest.fixture
def table(main):
    from apps.orders.models import Table

    return Table.objects.create(branch=main, label="T1")


@pytest.fixture
def kitchen_order(main, table, menu):
    """Two one-pizza lines already in the kitchen (pay-after): total 200.00."""
    from apps.orders import services

    order, _ = services.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    return services.send_to_kitchen(order=order)
