from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.audit.models import AuditEntry
from apps.inventory.models import BranchStock, StockMovement
from apps.orders import services
from apps.orders.models import Order, Table, VoidStatus
from apps.waste.models import WasteRecord


@pytest.fixture
def waiter(make_user, main):
    return make_user("waiter", "Waiter", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


def level(branch, ingredient):
    return BranchStock.objects.get(branch=branch, ingredient=ingredient).quantity


def fresh(order):
    return Order.objects.get(pk=order.pk)


def first_line(order):
    return order.lines.order_by("id").first()


@pytest.mark.django_db
def test_voiding_something_not_made_restores_stock_and_lowers_the_bill(
    main, menu, kitchen_order, waiter, manager
):
    line = first_line(kitchen_order)
    request = services.request_void(
        order=kitchen_order, line=line, reason="Guest changed their mind", actor=waiter
    )
    assert request.status == VoidStatus.PENDING
    assert fresh(kitchen_order).total == Decimal(
        "200.00")  # nothing changes until a manager decides

    decided = services.approve_void(
        request=request, disposition="not_made", actor=manager)
    order = fresh(kitchen_order)
    line.refresh_from_db()
    assert line.voided_at is not None
    assert (order.subtotal, order.tax, order.total) == (
        Decimal("86.96"), Decimal("13.04"), Decimal("100.00"),
    )
    assert (level(main, menu.flour), level(main, menu.cheese)) == (
        Decimal("9800"), Decimal("9900"))
    assert (decided.status, decided.decided_by, decided.disposition) == (
        VoidStatus.APPROVED, manager, "not_made",
    )
    assert WasteRecord.objects.count() == 0
    assert [e.event_type for e in order.events.order_by(
        "id")][-2:] == ["void_requested", "void_approved"]


@pytest.mark.django_db
def test_voiding_something_already_made_writes_it_off_as_waste(
    main, menu, kitchen_order, waiter, manager
):
    line = first_line(kitchen_order)
    request = services.request_void(
        order=kitchen_order, line=line, reason="Wrong dish", actor=waiter)
    services.approve_void(request=request, disposition="made", actor=manager)

    # The ingredients were used, so stock stays down; the loss is on record.
    assert (level(main, menu.flour), level(main, menu.cheese)) == (
        Decimal("9600"), Decimal("9800"))
    records = WasteRecord.objects.filter(reason="voided_dish")
    assert records.count() == 2
    assert sum(record.cost_total for record in records) == Decimal(
        "40")  # 200 g x 0.05 + 100 g x 0.30
    assert all(record.recorded_by == manager for record in records)
    kinds = set(
        StockMovement.objects.filter(
            reference_type="order_line", reference_id=str(line.public_id)
        ).values_list("movement_type", flat=True)
    )
    assert kinds == {"sale_consumption", "sale_reversal"}
    assert fresh(kitchen_order).total == Decimal("100.00")


@pytest.mark.django_db
def test_void_requests_are_validated(main, menu, kitchen_order, waiter):
    line = first_line(kitchen_order)
    with pytest.raises(ValidationError):
        services.request_void(order=kitchen_order,
                              line=line, reason="  ", actor=waiter)
    services.request_void(order=kitchen_order, line=line,
                          reason="Wrong dish", actor=waiter)
    with pytest.raises(ValidationError):  # one open request per item
        services.request_void(order=kitchen_order, line=line,
                              reason="Again", actor=waiter)

    other_table = Table.objects.create(branch=main, label="T9")
    other, _ = services.open_order(
        branch=main, actor=None, channel="waiter", table=other_table)
    stray = services.add_line(order=other, menu_item=menu.pizza, quantity=1)
    with pytest.raises(ValidationError):  # that item is not on this order
        services.request_void(order=kitchen_order, line=stray,
                              reason="Wrong order", actor=waiter)
    # a draft has nothing to void: just remove the item
    with pytest.raises(ValidationError):
        services.request_void(order=other, line=stray,
                              reason="Oops", actor=waiter)


@pytest.mark.django_db
def test_the_last_item_cannot_be_voided(main, table, menu, waiter, manager):
    order, _ = services.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    order = services.send_to_kitchen(order=order)
    request = services.request_void(order=order, line=first_line(
        order), reason="Wrong dish", actor=waiter)
    with pytest.raises(ValidationError):
        services.approve_void(
            request=request, disposition="not_made", actor=manager)
    assert fresh(order).total == Decimal("100.00")


@pytest.mark.django_db
def test_a_decision_is_final_and_must_be_valid(kitchen_order, waiter, manager):
    line = first_line(kitchen_order)
    request = services.request_void(
        order=kitchen_order, line=line, reason="Wrong dish", actor=waiter)
    with pytest.raises(ValidationError):
        services.approve_void(
            request=request, disposition="maybe", actor=manager)
    rejected = services.reject_void(
        request=request, actor=manager, note="It was cooked as ordered")
    assert rejected.status == VoidStatus.REJECTED and rejected.decided_by == manager
    with pytest.raises(ValidationError):
        services.approve_void(
            request=request, disposition="not_made", actor=manager)
    with pytest.raises(ValidationError):
        services.reject_void(request=request, actor=manager)
    line.refresh_from_db()
    assert line.voided_at is None and fresh(
        kitchen_order).total == Decimal("200.00")
    again = services.request_void(
        order=kitchen_order, line=line, reason="Guest insists", actor=waiter)
    # asking again after a rejection is allowed
    assert again.status == VoidStatus.PENDING


@pytest.mark.django_db
def test_a_manager_may_void_directly_but_it_is_recorded_as_self_approved(kitchen_order, manager):
    request = services.request_void(
        order=kitchen_order, line=first_line(kitchen_order), reason="Burnt", actor=manager
    )
    services.approve_void(request=request, disposition="made", actor=manager)
    entry = AuditEntry.objects.get(action="void.approved")
    assert entry.actor == manager and entry.after["self_approved"] is True
    assert entry.after["disposition"] == "made"


@pytest.mark.django_db
def test_cancelling_after_a_void_does_not_restock_the_voided_item_twice(
    main, menu, kitchen_order, waiter, manager
):
    request = services.request_void(
        order=kitchen_order, line=first_line(kitchen_order), reason="Wrong dish", actor=waiter
    )
    services.approve_void(
        request=request, disposition="not_made", actor=manager)
    services.cancel_order(order=kitchen_order,
                          reason="Table left", actor=manager)
    assert (level(main, menu.flour), level(main, menu.cheese)) == (
        Decimal("10000"), Decimal("10000"))


@pytest.mark.django_db
def test_cancelling_is_audited(kitchen_order, manager):
    services.cancel_order(order=kitchen_order,
                          reason="Kitchen fire", actor=manager)
    entry = AuditEntry.objects.get(action="order.cancelled")
    assert entry.actor == manager and entry.after["reason"] == "Kitchen fire"
