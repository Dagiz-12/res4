import uuid
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.core.models import AppendOnlyError
from apps.inventory.models import BranchStock
from apps.orders import services as orders
from apps.orders.models import Order, OrderStatus, PaymentStatus
from apps.payments import services
from apps.payments.models import DrawerSession, Payment


@pytest.fixture
def cashier(make_user, main):
    return make_user("cashier", "Cashier", main)


@pytest.fixture
def drawer(main, cashier):
    return services.open_drawer(branch=main, cashier=cashier, opening_float="500")


def new_sent_order(main, table, menu, quantity=2):
    """A table-service (pay-after) order already in the kitchen. Two pizzas total 200.00."""
    order, _ = orders.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    orders.add_line(order=order, menu_item=menu.pizza, quantity=quantity)
    return orders.send_to_kitchen(order=order)


@pytest.fixture
def sent_order(main, table, menu):
    return new_sent_order(main, table, menu)


def fresh(order):
    return Order.objects.get(pk=order.pk)


def flour_level(branch, menu):
    return BranchStock.objects.get(branch=branch, ingredient=menu.flour).quantity


# ---------- cash ----------

@pytest.mark.django_db
def test_cash_payment_gives_change_and_settles_the_order(sent_order, cashier, drawer):
    payment, created = services.record_payment(
        order=sent_order, method="cash", amount="200", tendered="500", actor=cashier
    )
    order = fresh(sent_order)
    assert created is True
    assert payment.tendered - payment.amount == Decimal("300")  # change due
    assert payment.drawer == drawer and payment.reference == ""
    assert (order.amount_paid, order.payment_status) == (
        Decimal("200.00"), PaymentStatus.PAID)
    assert order.status == OrderStatus.IN_KITCHEN  # paying does not move the food


@pytest.mark.django_db
def test_cash_needs_an_open_drawer(sent_order, cashier):
    with pytest.raises(ValidationError):
        services.record_payment(
            order=sent_order, method="cash", amount="200", actor=cashier)
    assert Payment.objects.count() == 0


@pytest.mark.django_db
def test_partial_payments_add_up_and_overpaying_is_refused(sent_order, cashier, drawer):
    services.record_payment(
        order=sent_order, method="cash", amount="120", actor=cashier)
    assert fresh(sent_order).payment_status == PaymentStatus.PARTIAL
    with pytest.raises(ValidationError):  # only 80 is still due
        services.record_payment(
            order=sent_order, method="cash", amount="100", actor=cashier)
    assert fresh(sent_order).amount_paid == Decimal("120.00")
    services.record_payment(
        order=sent_order, method="cash", amount="80", actor=cashier)
    assert fresh(sent_order).payment_status == PaymentStatus.PAID
    with pytest.raises(ValidationError):  # nothing left to pay
        services.record_payment(
            order=sent_order, method="cash", amount="1", actor=cashier)


@pytest.mark.django_db
def test_cash_handed_over_must_cover_the_amount(sent_order, cashier, drawer):
    with pytest.raises(ValidationError):
        services.record_payment(
            order=sent_order, method="cash", amount="200", tendered="150", actor=cashier
        )


# ---------- card and mobile money ----------

@pytest.mark.django_db
def test_card_and_mobile_payments_need_a_reference_and_the_exact_amount(
    main, table, menu, sent_order, cashier
):
    for bad in (
        # no reference
        {"method": "mobile_money", "amount": "50"},
        {"method": "card", "amount": "50", "reference": "A1",
            "tendered": "60"},   # no change on cards
        # unknown method
        {"method": "cheque", "amount": "50"},
    ):
        with pytest.raises(ValidationError):
            services.record_payment(order=sent_order, actor=cashier, **bad)

    payment, _ = services.record_payment(
        order=sent_order, method="mobile_money", amount="50", reference="TXN-1", actor=cashier
    )
    assert payment.drawer is None and payment.tendered == payment.amount

    other = new_sent_order(main, table, menu)
    with pytest.raises(ValidationError):  # one transfer cannot pay two bills
        services.record_payment(
            order=other, method="mobile_money", amount="50", reference="TXN-1", actor=cashier
        )


# ---------- retries and states ----------

@pytest.mark.django_db
def test_repeating_a_client_ref_returns_the_original_payment(sent_order, cashier, drawer):
    ref = uuid.uuid4()
    first, created_first = services.record_payment(
        order=sent_order, method="cash", amount="50", actor=cashier, client_ref=ref
    )
    second, created_second = services.record_payment(
        order=sent_order, method="cash", amount="50", actor=cashier, client_ref=ref
    )
    assert first.pk == second.pk and (
        created_first, created_second) == (True, False)
    assert Payment.objects.count() == 1
    assert fresh(sent_order).amount_paid == Decimal("50.00")  # not 100
    with pytest.raises(ValidationError):  # same ref, different amount: a client bug
        services.record_payment(
            order=sent_order, method="cash", amount="60", actor=cashier, client_ref=ref
        )


@pytest.mark.django_db
def test_drafts_and_cancelled_orders_cannot_be_paid(main, table, menu, cashier, drawer):
    draft, _ = orders.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    orders.add_line(order=draft, menu_item=menu.pizza, quantity=1)
    with pytest.raises(ValidationError):
        services.record_payment(
            order=draft, method="cash", amount="50", actor=cashier)
    orders.cancel_order(order=draft, reason="Guest left")
    with pytest.raises(ValidationError):
        services.record_payment(
            order=draft, method="cash", amount="50", actor=cashier)


@pytest.mark.django_db
def test_cancelling_a_paid_order_leaves_a_refund_due(sent_order, cashier, drawer):
    services.record_payment(
        order=sent_order, method="cash", amount="50", actor=cashier)
    cancelled = orders.cancel_order(order=sent_order, reason="Changed my mind")
    assert cancelled.status == OrderStatus.CANCELLED
    assert cancelled.refund_due == Decimal(
        "50.00")  # owed back, not yet paid back


# ---------- pay-first ----------

@pytest.mark.django_db
def test_pay_first_orders_reach_the_kitchen_only_when_fully_paid(main, menu, cashier, drawer):
    order, _ = orders.open_order(
        branch=main, actor=cashier, channel="takeaway")
    orders.add_line(order=order, menu_item=menu.pizza, quantity=2)
    held = orders.send_to_kitchen(order=order, actor=cashier)
    assert held.status == OrderStatus.AWAITING_PAYMENT
    assert flour_level(main, menu) == Decimal("10000")  # nothing deducted yet

    services.record_payment(order=order, method="cash",
                            amount="150", actor=cashier)
    # part-paid is not enough
    assert fresh(order).status == OrderStatus.AWAITING_PAYMENT
    services.record_payment(order=order, method="cash",
                            amount="50", actor=cashier)

    paid = fresh(order)
    assert (paid.status, paid.payment_status) == (
        OrderStatus.IN_KITCHEN, PaymentStatus.PAID)
    assert paid.sent_at is not None
    assert flour_level(main, menu) == Decimal("9600")
    assert paid.lines.get().cost_total == Decimal("80")
    assert [e.event_type for e in paid.events.order_by("id")] == [
        "created", "line_added", "awaiting_payment", "payment", "payment", "sent",
    ]


@pytest.mark.django_db
def test_an_unpaid_held_order_can_be_abandoned_without_touching_stock(main, menu, cashier):
    order, _ = orders.open_order(
        branch=main, actor=cashier, channel="takeaway")
    orders.add_line(order=order, menu_item=menu.pizza, quantity=1)
    orders.send_to_kitchen(order=order, actor=cashier)
    cancelled = orders.cancel_order(order=order, reason="Customer walked off")
    assert cancelled.status == OrderStatus.CANCELLED
    assert flour_level(main, menu) == Decimal("10000")


# ---------- the drawer ----------

@pytest.mark.django_db
def test_closing_compares_counted_cash_with_what_the_drawer_should_hold(
    main, table, menu, cashier, drawer
):
    first = new_sent_order(main, table, menu)
    second = new_sent_order(main, table, menu)
    services.record_payment(order=first, method="cash",
                            amount="200", actor=cashier)
    services.record_payment(
        order=second, method="mobile_money", amount="100", reference="TXN-9", actor=cashier
    )
    closed = services.close_drawer(
        drawer=drawer, counted_cash="690", actor=cashier)
    # 500 float + 200 cash; mobile money is not in the drawer
    assert closed.expected_cash == Decimal("700.00")
    assert closed.variance == Decimal("-10.00")       # ten short
    assert closed.closed_at is not None
    with pytest.raises(ValidationError):  # no cash after closing
        services.record_payment(
            order=second, method="cash", amount="100", actor=cashier)
    with pytest.raises(ValidationError):  # and it cannot be closed twice
        services.close_drawer(drawer=drawer, counted_cash="690", actor=cashier)


@pytest.mark.django_db
def test_a_cashier_can_have_only_one_open_drawer(main, cashier, drawer):
    with pytest.raises(ValidationError):
        services.open_drawer(branch=main, cashier=cashier)
    with pytest.raises(IntegrityError), transaction.atomic():  # the database says no too
        DrawerSession.objects.create(
            branch=main, cashier=cashier, opening_float=0)


@pytest.mark.django_db
def test_opening_float_must_be_a_sane_amount(main, cashier):
    for bad in ("-5", "10.555"):
        with pytest.raises(ValidationError):
            services.open_drawer(
                branch=main, cashier=cashier, opening_float=bad)


# ---------- the database as the last line of defense ----------

@pytest.mark.django_db
def test_the_database_rejects_malformed_money_records(sent_order, main, cashier):
    base = dict(
        order=sent_order, branch=main, business_date=sent_order.business_date,
        amount=Decimal("10"), tendered=Decimal("10"), received_by=cashier,
    )
    for bad in (
        # cash without a drawer
        {"method": "cash"},
        # card without a reference
        {"method": "card", "reference": ""},
        {"method": "card", "reference": "A1",
            "tendered": Decimal("20")},  # change on a card
        {"method": "card", "reference": "A2",
            "amount": Decimal("0"), "tendered": Decimal("0")},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Payment.objects.create(**{**base, **bad})
        # refunding more than was paid
        with pytest.raises(IntegrityError), transaction.atomic():
            Order.objects.filter(pk=sent_order.pk).update(
                amount_refunded=Decimal("999.00"))


@pytest.mark.django_db
def test_payments_cannot_be_edited(sent_order, cashier, drawer):
    payment, _ = services.record_payment(
        order=sent_order, method="cash", amount="50", actor=cashier)
    payment.amount = Decimal("1")
    with pytest.raises(AppendOnlyError):
        payment.save()
    with pytest.raises(AppendOnlyError):
        Payment.objects.all().delete()
