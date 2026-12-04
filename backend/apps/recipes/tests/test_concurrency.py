import threading
from decimal import Decimal

import pytest
from django.db import connections

from apps.catalog.models import Category, MenuItem
from apps.inventory.models import Ingredient
from apps.recipes.services import create_recipe_version
from apps.tenancy.models import Organization


@pytest.mark.django_db(transaction=True)
def test_simultaneous_saves_get_distinct_consecutive_versions():
    org = Organization.objects.create(name="Demo Group", slug="demo")
    category = Category.objects.create(organization=org, name="Mains")
    pizza = MenuItem.objects.create(
        organization=org, category=category, name="Pizza", base_price=Decimal("100.00")
    )
    flour = Ingredient.objects.create(
        organization=org, name="Flour", base_unit="g")

    workers = 5
    barrier = threading.Barrier(workers)
    versions, errors = [], []

    def worker():
        try:
            barrier.wait()
            recipe = create_recipe_version(
                menu_item=pizza, lines=[{"ingredient": flour, "quantity": 100}]
            )
            versions.append(recipe.version)
        except Exception as exc:
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert sorted(versions) == [1, 2, 3, 4, 5]
