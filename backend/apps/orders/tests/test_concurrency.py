import threading
from decimal import Decimal

import pytest
from django.db import connections

from apps.catalog.models import Category, MenuItem
from apps.inventory.models import BranchStock, Ingredient
from apps.inventory.services import receive_stock
from apps.orders import services
from apps.recipes.services import create_recipe_version
from apps.tenancy.models import Branch, Organization
from apps.orders.policy import set_payment_policy


@pytest.mark.django_db(transaction=True)
def test_orders_that_use_ingredients_in_opposite_order_do_not_deadlock():
    org = Organization.objects.create(name="Demo Group", slug="demo")
    branch = Branch.objects.create(organization=org, name="Main", code="MAIN")
    category = Category.objects.create(organization=org, name="Mains")
    flour = Ingredient.objects.create(
        organization=org, name="Flour", base_unit="g")
    cheese = Ingredient.objects.create(
        organization=org, name="Cheese", base_unit="g")
    for ingredient in (flour, cheese):
        receive_stock(branch=branch, ingredient=ingredient,
                      quantity=100000, unit_cost="0.05")

    def item(name, lines):
        menu_item = MenuItem.objects.create(
            organization=org, category=category, name=name, base_price=Decimal(
                "50.00")
        )
        create_recipe_version(menu_item=menu_item, lines=lines)
        return menu_item

    # Same ingredients, listed in opposite orders.
    item_a = item("A", [{"ingredient": flour, "quantity": 100}, {
                  "ingredient": cheese, "quantity": 50}])
    item_b = item("B", [{"ingredient": cheese, "quantity": 50}, {
                  "ingredient": flour, "quantity": 100}])
    set_payment_policy(branch=branch, channel="takeaway", mode="pay_after")

    workers = 8
    barrier = threading.Barrier(workers)
    numbers, errors = [], []

    def worker(index):
        try:
            barrier.wait()
            order, _ = services.open_order(
                branch=branch, actor=None, channel="takeaway")
            services.add_line(order=order, menu_item=item_a if index %
                              2 else item_b, quantity=1)
            services.send_to_kitchen(order=order)
            numbers.append(order.number)
        except Exception as exc:
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(i,))
               for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    # no duplicate order numbers
    assert sorted(numbers) == list(range(1, workers + 1))
    assert BranchStock.objects.get(
        branch=branch, ingredient=flour).quantity == Decimal("99200")
    assert BranchStock.objects.get(
        branch=branch, ingredient=cheese).quantity == Decimal("99600")
