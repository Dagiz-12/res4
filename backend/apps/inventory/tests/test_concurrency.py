import threading
from decimal import Decimal

import pytest
from django.db import connections

from apps.inventory.models import BranchStock, Ingredient, MovementType, StockMovement
from apps.inventory.services import receive_stock, record_waste
from apps.tenancy.models import Branch, Organization


@pytest.mark.django_db(transaction=True)
def test_concurrent_movements_do_not_lose_updates():
    org = Organization.objects.create(name="Demo Group", slug="demo")
    branch = Branch.objects.create(organization=org, name="Main", code="MAIN")
    flour = Ingredient.objects.create(
        organization=org, name="Flour", base_unit="g")
    receive_stock(branch=branch, ingredient=flour,
                  quantity=1000, unit_cost="0.05")

    workers = 10
    # release every thread at the same instant
    barrier = threading.Barrier(workers)
    errors = []

    def worker():
        try:
            barrier.wait()
            record_waste(branch=branch, ingredient=flour,
                         quantity=10, reason="race test")
        except Exception as exc:  # collected so the test can fail with details
            errors.append(exc)
        finally:
            connections.close_all()  # each thread opened its own connection

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert BranchStock.objects.get(
        branch=branch, ingredient=flour).quantity == Decimal("900")
    balances = list(
        StockMovement.objects.filter(movement_type=MovementType.WASTE)
        .order_by("id")
        .values_list("balance_after", flat=True)
    )
    # Serialized by the lock, each movement saw the previous one's result.
    assert balances == [Decimal(990 - 10 * i) for i in range(workers)]
