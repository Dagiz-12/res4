import threading
import uuid
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import connections

from apps.accounts.models import User
from apps.catalog.models import Category, MenuItem
from apps.orders import services as orders
from apps.orders.models import Order, Table
from apps.payments import services
from apps.payments.models import Payment
from apps.tenancy.models import Branch, Organization


@pytest.mark.django_db(transaction=True)
def test_simultaneous_payments_cannot_pay_a_bill_twice():
    org = Organization.objects.create(name="Demo Group", slug="demo")
    branch = Branch.objects.create(organization=org, name="Main", code="MAIN")
    table = Table.objects.create(branch=branch, label="T1")
    category = Category.objects.create(organization=org, name="Mains")
    item = MenuItem.objects.create(
        organization=org, category=category, name="Soup", base_price=Decimal("100.00")
    )
    cashier = User.objects.create_user(
        username="c", password="x-Strong-pass-1", organization=org)
    services.open_drawer(branch=branch, cashier=cashier, opening_float=0)
    order, _ = orders.open_order(
        branch=branch, actor=None, channel="waiter", table=table)
    orders.add_line(order=order, menu_item=item, quantity=1)
    orders.send_to_kitchen(order=order)  # total 100.00

    workers = 6
    barrier = threading.Barrier(workers)
    outcomes, errors = [], []

    def worker():
        try:
            barrier.wait()
            services.record_payment(
                order=order, method="cash", amount="100", actor=cashier, client_ref=uuid.uuid4()
            )
            outcomes.append("paid")
        except ValidationError:
            outcomes.append("refused")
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
    assert sorted(outcomes) == ["paid"] + ["refused"] * (workers - 1)
    assert Payment.objects.count() == 1
    assert Order.objects.get(pk=order.pk).amount_paid == Decimal("100.00")
