from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.catalog.models import Category, MenuItem
from apps.inventory.models import Ingredient
from apps.inventory.services import receive_stock
from apps.orders.models import Table
from apps.recipes.services import create_recipe_version


@pytest.fixture
def menu(org, main):
    """A pizza that costs 40 to make at Main: 200 g flour (0.05/g) + 100 g cheese (0.30/g)."""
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
    return Table.objects.create(branch=main, label="T1")
