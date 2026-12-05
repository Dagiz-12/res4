import uuid
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.catalog.models import BranchMenuItem, MenuItem
from apps.inventory.models import BranchStock, StockMovement
from apps.orders import services
from apps.orders.models import OrderStatus, Table
from apps.recipes.services import create_recipe_version
from apps.tenancy.models import Organization
from apps.orders.policy import set_payment_policy


@pytest.fixture
def order(main, table):
    new_order, _ = services.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    return new_order


def level(branch, ingredient):
    return BranchStock.objects.get(branch=branch, ingredient=ingredient).quantity


def ledger_sum(branch, ingredient):
    return sum(
        m.quantity_delta for m in StockMovement.objects.filter(branch=branch, ingredient=ingredient)
    )


# ---------- opening orders ----------

@pytest.mark.django_db
def test_numbers_count_up_per_branch_and_business_day(main, bole):
    first, _ = services.open_order(branch=main, actor=None, channel="takeaway")
    second, _ = services.open_order(
        branch=main, actor=None, channel="takeaway")
    other, _ = services.open_order(branch=bole, actor=None, channel="takeaway")
    assert (first.number, second.number, other.number) == (1, 2, 1)


@pytest.mark.django_db
def test_order_type_rules(main, bole, table):
    with pytest.raises(ValidationError):  # table service without a table
        services.open_order(branch=main, actor=None, channel="waiter")
    with pytest.raises(ValidationError):  # another branch's table
        services.open_order(branch=bole, actor=None,
                            channel="waiter", table=table)
    with pytest.raises(ValidationError):  # takeaway with a table
        services.open_order(branch=main, actor=None,
                            channel="takeaway", table=table)
    with pytest.raises(ValidationError):  # QR orders have their own flow
        services.open_order(branch=main, actor=None, channel="qr")


@pytest.mark.django_db
def test_repeating_a_client_ref_returns_the_same_order(main):
    ref = uuid.uuid4()
    first, created_first = services.open_order(
        branch=main, actor=None, channel="takeaway", client_ref=ref
    )
    second, created_second = services.open_order(
        branch=main, actor=None, channel="takeaway", client_ref=ref
    )
    assert first.pk == second.pk
    assert (created_first, created_second) == (True, False)


# ---------- lines and totals ----------

@pytest.mark.django_db
def test_price_is_frozen_when_the_line_is_added(order, menu):
    line = services.add_line(order=order, menu_item=menu.pizza, quantity=2)
    menu.pizza.base_price = Decimal("150.00")
    menu.pizza.save()
    line.refresh_from_db()
    order.refresh_from_db()
    assert line.unit_price == Decimal("100.00")
    # 200.00 includes 15% tax: 26.09 of it is tax.
    assert (order.subtotal, order.tax, order.total) == (
        Decimal("173.91"), Decimal("26.09"), Decimal("200.00"),
    )


@pytest.mark.django_db
def test_tax_added_on_top_when_prices_exclude_it(org, main, table, menu):
    org.prices_include_tax = False
    org.save()
    order, _ = services.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    services.add_line(order=order, menu_item=menu.pizza, quantity=2)
    order.refresh_from_db()
    assert (order.subtotal, order.tax, order.total) == (
        Decimal("200.00"), Decimal("30.00"), Decimal("230.00"),
    )


@pytest.mark.django_db
def test_removing_a_line_recalculates_the_total(order, menu):
    line = services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    services.remove_line(order=order, line=line)
    order.refresh_from_db()
    assert order.total == Decimal("0.00")
    assert order.lines.count() == 0


@pytest.mark.django_db
def test_invalid_lines_are_rejected(org, main, order, menu):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = MenuItem.objects.create(
        organization=rival, category=menu.category, name="Theirs", base_price=Decimal("5.00")
    )
    entry = BranchMenuItem.objects.create(
        branch=main, menu_item=menu.pizza, is_available=False)
    with pytest.raises(ValidationError):  # switched off at this branch
        services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    entry.delete()
    for bad_quantity in (0, 101, -1, "2", True):
        with pytest.raises(ValidationError):
            services.add_line(
                order=order, menu_item=menu.pizza, quantity=bad_quantity)
    with pytest.raises(ValidationError):  # another organization's item
        services.add_line(order=order, menu_item=foreign, quantity=1)
    menu.pizza.is_active = False
    with pytest.raises(ValidationError):  # retired from the menu
        services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    assert order.lines.count() == 0


# ---------- sending to the kitchen ----------

@pytest.mark.django_db
def test_sending_deducts_stock_and_freezes_the_cost(main, order, menu):
    services.add_line(order=order, menu_item=menu.pizza, quantity=2)
    sent = services.send_to_kitchen(order=order)
    line = sent.lines.get()

    assert sent.status == OrderStatus.IN_KITCHEN and sent.sent_at is not None
    assert level(main, menu.flour) == Decimal("9600")   # 2 x 200 g
    assert level(main, menu.cheese) == Decimal("9800")  # 2 x 100 g
    assert line.cost_total == Decimal("80")             # 2 x 40
    assert line.cost_known and line.recipe_version == 1
    moves = StockMovement.objects.filter(
        reference_type="order_line", reference_id=str(line.public_id))
    assert moves.count() == 2
    assert {m.movement_type for m in moves} == {"sale_consumption"}
    assert [e.event_type for e in sent.events.order_by("id")] == [
        "created", "line_added", "sent"]


@pytest.mark.django_db
def test_an_order_can_only_be_sent_once_and_not_empty(order, menu):
    with pytest.raises(ValidationError):
        services.send_to_kitchen(order=order)  # nothing on it yet
    services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    services.send_to_kitchen(order=order)
    with pytest.raises(ValidationError):
        # a second tap must not deduct again
        services.send_to_kitchen(order=order)
    with pytest.raises(ValidationError):
        services.add_line(order=order, menu_item=menu.pizza,
                          quantity=1)  # locked now


@pytest.mark.django_db
def test_an_item_without_a_recipe_sells_but_is_flagged(main, order, menu):
    water = MenuItem.objects.create(
        organization=menu.pizza.organization, category=menu.category, name="Water",
        base_price=Decimal("20.00"),
    )
    services.add_line(order=order, menu_item=water, quantity=1)
    line = services.send_to_kitchen(order=order).lines.get()
    assert line.cost_known is False and line.cost_total == 0 and line.recipe_version is None
    assert StockMovement.objects.filter(
        reference_type="order_line").count() == 0


@pytest.mark.django_db
def test_selling_with_unknown_costs_still_works_and_is_flagged(bole, menu):
    set_payment_policy(branch=bole, channel="takeaway", mode="pay_after")
    # Bole has never bought flour or cheese: stock goes negative and cost is unknown.
    order, _ = services.open_order(branch=bole, actor=None, channel="takeaway")
    services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    line = services.send_to_kitchen(order=order).lines.get()
    assert level(bole, menu.flour) == Decimal("-200")
    assert line.cost_known is False


@pytest.mark.django_db
def test_consumption_is_rounded_once_per_line_not_per_portion(org, main, order, menu):
    roll = MenuItem.objects.create(
        organization=org, category=menu.category, name="Roll", base_price=Decimal("10.00")
    )
    create_recipe_version(  # 100 g of flour makes 3 rolls: 33.333... g each
        menu_item=roll, lines=[{"ingredient": menu.flour, "quantity": 100}], yield_portions=3
    )
    services.add_line(order=order, menu_item=roll, quantity=3)
    services.send_to_kitchen(order=order)
    assert level(main, menu.flour) == Decimal(
        "9900.000")  # 100.000 removed, not 99.999


# ---------- the state machine ----------

@pytest.mark.django_db
def test_the_kitchen_flow_and_its_limits(order, menu):
    with pytest.raises(ValidationError):
        services.mark_ready(order=order)  # still a draft
    services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    services.send_to_kitchen(order=order)
    with pytest.raises(ValidationError):
        services.mark_served(order=order)  # not ready yet
    assert services.mark_ready(order=order).status == OrderStatus.READY
    assert services.mark_served(order=order).status == OrderStatus.SERVED
    with pytest.raises(ValidationError):
        services.cancel_order(
            order=order, reason="Changed my mind")  # served: too late


# ---------- cancelling ----------

@pytest.mark.django_db
def test_cancelling_a_draft_touches_no_stock(main, order, menu):
    services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    cancelled = services.cancel_order(order=order, reason="Guest left")
    assert cancelled.status == OrderStatus.CANCELLED and cancelled.cancelled_reason == "Guest left"
    assert level(main, menu.flour) == Decimal("10000")
    assert StockMovement.objects.filter(
        movement_type="sale_reversal").count() == 0


@pytest.mark.django_db
def test_cancelling_a_sent_order_puts_the_ingredients_back(main, order, menu):
    services.add_line(order=order, menu_item=menu.pizza, quantity=2)
    services.send_to_kitchen(order=order)
    services.cancel_order(order=order, reason="Kitchen fire")
    assert level(main, menu.flour) == Decimal("10000")
    assert level(main, menu.cheese) == Decimal("10000")
    assert StockMovement.objects.filter(
        movement_type="sale_reversal").count() == 2
    # The ledger still adds up exactly to the stock level.
    assert ledger_sum(main, menu.flour) == level(main, menu.flour)
    assert ledger_sum(main, menu.cheese) == level(main, menu.cheese)


@pytest.mark.django_db
def test_cancelling_needs_a_reason_and_cannot_repeat(main, order, menu):
    services.add_line(order=order, menu_item=menu.pizza, quantity=1)
    services.send_to_kitchen(order=order)
    with pytest.raises(ValidationError):
        services.cancel_order(order=order, reason="   ")
    services.cancel_order(order=order, reason="Wrong table")
    with pytest.raises(ValidationError):
        # would put stock back twice
        services.cancel_order(order=order, reason="Again")
    assert level(main, menu.flour) == Decimal("10000")
