import threading
import uuid
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections, transaction

from apps.accounts.models import User
from apps.audit.models import AuditEntry
from apps.catalog.models import Category, MenuItem
from apps.core.models import AppendOnlyError
from apps.orders import services as orders
from apps.orders.models import Order, OrderStatus, PaymentStatus, Table
from apps.payments import services
from apps.payments.models import Refund
from apps.tenancy.models import Branch, Organization


@pytest.fixture
def cashier(make_user, main):
    return make_user("cashier", "Cashier", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


@pytest.fixture
def manager_drawer(main, manager):
    return services.open_drawer(branch=main, cashier=manager, opening_float="500")


@pytest.fixture
def paid_order(main, kitchen_order, cashier):
    """The 200.00 kitchen order, paid in cash at the cashier's drawer."""
    services.open_drawer(branch=main, cashier=cashier, opening_float="0")
    services.record_payment(order=kitchen_order,
                            method="cash", amount="200", actor=cashier)
    return Order.objects.get(pk=kitchen_order.pk)


def fresh(order):
    return Order.objects.get(pk=order.pk)


def void_first_line(order, actor, disposition="not_made"):
    line = order.lines.order_by("id").first()
    request = orders.request_void(
        order=order, line=line, reason="Wrong dish", actor=actor)
    return orders.approve_void(request=request, disposition=disposition, actor=actor)


@pytest.mark.django_db
def test_a_void_leaves_money_owed_and_a_refund_pays_it_back(paid_order, manager, manager_drawer):
    void_first_line(paid_order, manager)
    owed = fresh(paid_order)
    assert (owed.total, owed.amount_paid, owed.payment_status) == (
        Decimal("100.00"), Decimal("200.00"), PaymentStatus.PAID,
    )
    assert owed.refund_due == Decimal("100.00")

    refund, created = services.issue_refund(
        order=paid_order, method="cash", amount="100", reason="Item voided", actor=manager
    )
    settled = fresh(paid_order)
    assert created is True and refund.drawer == manager_drawer
    assert (settled.amount_refunded, settled.refund_due) == (
        Decimal("100.00"), Decimal("0.00"))
    # still fully paid for what remains
    assert settled.payment_status == PaymentStatus.PAID
    audit = AuditEntry.objects.get(action="refund.issued")
    assert audit.actor == manager and audit.after["reason"] == "Item voided"


@pytest.mark.django_db
def test_refunds_cannot_exceed_what_is_due(paid_order, manager, manager_drawer):
    # nothing is due yet: the order is exactly paid
    with pytest.raises(ValidationError):
        services.issue_refund(order=paid_order, method="cash",
                              amount="10", reason="Goodwill", actor=manager)
    void_first_line(paid_order, manager)
    with pytest.raises(ValidationError):
        services.issue_refund(order=paid_order, method="cash",
                              amount="150", reason="x", actor=manager)
    services.issue_refund(order=paid_order, method="cash",
                          amount="60", reason="Part one", actor=manager)
    with pytest.raises(ValidationError):  # only 40 is left
        services.issue_refund(order=paid_order, method="cash",
                              amount="60", reason="Part two", actor=manager)
    services.issue_refund(order=paid_order, method="cash",
                          amount="40", reason="Part two", actor=manager)
    assert fresh(paid_order).refund_due == Decimal("0.00")


@pytest.mark.django_db
def test_money_goes_back_the_way_it_came(paid_order, manager, manager_drawer):
    void_first_line(paid_order, manager)  # paid in cash
    with pytest.raises(ValidationError):
        services.issue_refund(
            order=paid_order, method="card", amount="100", reason="x", actor=manager, reference="R-1"
        )
    assert Refund.objects.count() == 0


@pytest.mark.django_db
def test_cancelling_a_paid_order_and_refunding_all_of_it(paid_order, manager, manager_drawer):
    orders.cancel_order(order=paid_order, reason="Kitchen fire", actor=manager)
    assert fresh(paid_order).refund_due == Decimal("200.00")
    services.issue_refund(order=paid_order, method="cash",
                          amount="200", reason="Order cancelled", actor=manager)
    done = fresh(paid_order)
    assert (done.status, done.payment_status, done.refund_due) == (
        OrderStatus.CANCELLED, PaymentStatus.REFUNDED, Decimal("0.00"),
    )


@pytest.mark.django_db
def test_electronic_refunds_need_a_unique_reference(main, table, menu, cashier, manager):
    def paid_by_mobile(reference):
        order, _ = orders.open_order(
            branch=main, actor=None, channel="waiter", table=table)
        orders.add_line(order=order, menu_item=menu.pizza, quantity=1)
        orders.add_line(order=order, menu_item=menu.pizza, quantity=1)
        order = orders.send_to_kitchen(order=order)
        services.record_payment(
            order=order, method="mobile_money", amount="200", reference=reference, actor=cashier
        )
        void_first_line(order, manager)
        return order

    first, second = paid_by_mobile("TXN-A"), paid_by_mobile("TXN-B")
    with pytest.raises(ValidationError):  # no reversal id
        services.issue_refund(order=first, method="mobile_money",
                              amount="100", reason="x", actor=manager)
    services.issue_refund(
        order=first, method="mobile_money", amount="100", reason="Item voided", actor=manager, reference="RF-1"
    )
    with pytest.raises(ValidationError):  # the same reversal cannot cover two orders
        services.issue_refund(
            order=second, method="mobile_money", amount="100", reason="Item voided", actor=manager, reference="RF-1"
        )


@pytest.mark.django_db
def test_a_retried_refund_is_not_paid_twice(paid_order, manager, manager_drawer):
    void_first_line(paid_order, manager)
    ref = uuid.uuid4()
    one, created_one = services.issue_refund(
        order=paid_order, method="cash", amount="50", reason="Part", actor=manager, client_ref=ref
    )
    two, created_two = services.issue_refund(
        order=paid_order, method="cash", amount="50", reason="Part", actor=manager, client_ref=ref
    )
    assert one.pk == two.pk and (created_one, created_two) == (True, False)
    assert fresh(paid_order).amount_refunded == Decimal("50.00")


@pytest.mark.django_db
def test_cash_out_needs_a_drawer_and_a_reason(paid_order, manager):
    void_first_line(paid_order, manager)
    with pytest.raises(ValidationError):  # the manager has not opened a drawer
        services.issue_refund(order=paid_order, method="cash",
                              amount="100", reason="x", actor=manager)
    services.open_drawer(branch=paid_order.branch,
                         cashier=manager, opening_float="0")
    with pytest.raises(ValidationError):
        services.issue_refund(order=paid_order, method="cash",
                              amount="100", reason="  ", actor=manager)


@pytest.mark.django_db
def test_the_drawer_expects_less_cash_after_a_cash_refund(paid_order, manager, manager_drawer):
    void_first_line(paid_order, manager)
    services.issue_refund(order=paid_order, method="cash",
                          amount="100", reason="Item voided", actor=manager)
    closed = services.close_drawer(
        drawer=manager_drawer, counted_cash="400", actor=manager)
    assert closed.expected_cash == Decimal(
        "400.00")  # 500 float - 100 paid out
    assert closed.variance == Decimal("0.00")


@pytest.mark.django_db
def test_the_database_guards_refunds_itself(paid_order, main, manager, manager_drawer):
    void_first_line(paid_order, manager)
    with pytest.raises(IntegrityError), transaction.atomic():  # cash refund with no drawer
        Refund.objects.create(
            order=paid_order, branch=main, business_date=paid_order.business_date,
            method="cash", amount=Decimal("10"), reason="x", issued_by=manager,
        )
    with pytest.raises(IntegrityError), transaction.atomic():  # refunded more than was paid
        Order.objects.filter(pk=paid_order.pk).update(
            amount_refunded=Decimal("999.00"))


@pytest.mark.django_db
def test_refunds_cannot_be_edited(paid_order, manager, manager_drawer):
    void_first_line(paid_order, manager)
    refund, _ = services.issue_refund(
        order=paid_order, method="cash", amount="10", reason="Part", actor=manager
    )
    refund.amount = Decimal("1")
    with pytest.raises(AppendOnlyError):
        refund.save()
    with pytest.raises(AppendOnlyError):
        Refund.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_simultaneous_refunds_cannot_pay_out_more_than_is_owed():
    org = Organization.objects.create(name="Demo Group", slug="demo")
    branch = Branch.objects.create(organization=org, name="Main", code="MAIN")
    table = Table.objects.create(branch=branch, label="T1")
    category = Category.objects.create(organization=org, name="Mains")
    item = MenuItem.objects.create(
        organization=org, category=category, name="Soup", base_price=Decimal("100.00")
    )
    staff = User.objects.create_user(
        username="s", password="x-Strong-pass-1", organization=org)
    services.open_drawer(branch=branch, cashier=staff, opening_float=0)
    order, _ = orders.open_order(
        branch=branch, actor=None, channel="waiter", table=table)
    orders.add_line(order=order, menu_item=item, quantity=1)
    order = orders.send_to_kitchen(order=order)
    services.record_payment(order=order, method="cash",
                            amount="100", actor=staff)
    orders.cancel_order(order=order, reason="Kitchen fire",
                        actor=staff)  # 100.00 is now owed back

    workers = 6
    barrier = threading.Barrier(workers)
    outcomes, errors = [], []

    def worker():
        try:
            barrier.wait()
            services.issue_refund(
                order=order, method="cash", amount="100", reason="Order cancelled",
                actor=staff, client_ref=uuid.uuid4(),
            )
            outcomes.append("refunded")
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
    assert sorted(outcomes) == ["refunded"] + ["refused"] * (workers - 1)
    assert Order.objects.get(pk=order.pk).amount_refunded == Decimal("100.00")
