import threading
import uuid
from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections, transaction

from apps.accounts.models import User
from apps.audit.models import AuditEntry
from apps.core.models import AppendOnlyError
from apps.inventory.models import BranchStock, Ingredient, StockMovement
from apps.procurement import services
from apps.procurement.models import GoodsReceipt, PurchaseOrder, Supplier
from apps.tenancy.models import Branch, Organization


def ordered(main, supplier, actor, *entries):
    order = services.create_purchase_order(
        branch=main, supplier=supplier, actor=actor,
        lines=[{"supplier_item": item, "packs": packs}
               for item, packs in entries],
    )
    return services.place_order(purchase_order=order, actor=actor)


def got(item, packs, price):
    return {"supplier_item": item, "packs": packs, "unit_price": price}


def stock(branch, ingredient):
    return BranchStock.objects.get(branch=branch, ingredient=ingredient)


@pytest.mark.django_db
def test_receiving_against_an_order_moves_stock_updates_the_average_and_records_the_invoice_price(
    main, menu, supplier, sack, keeper
):
    order = ordered(main, supplier, keeper, (sack, 1))
    receipt, created = services.receive_goods(
        branch=main, supplier=supplier, purchase_order=order, lines=[
            got(sack, 1, "2600")],
        actor=keeper, invoice_number="inv-77",
    )
    assert created is True and receipt.invoice_number == "INV-77" and receipt.received_by == keeper

    flour = stock(main, menu.flour)
    # 10,000 g on the shelf + a 50,000 g sack
    assert flour.quantity == Decimal("60000")
    # (10,000 x 0.05 + 50,000 x 0.052) / 60,000
    assert flour.avg_cost == Decimal("0.051667")

    line = receipt.lines.get()
    assert (line.ordered_unit_price, line.unit_price) == (
        Decimal("2500.00"), Decimal("2600.00"))
    movement = line.movement
    assert (movement.movement_type, movement.reference_type) == (
        "purchase_receipt", "goods_receipt")
    assert (movement.reference_id, movement.created_by) == (
        str(receipt.public_id), keeper)
    assert movement.unit_cost == Decimal("0.052")

    order.refresh_from_db()
    assert order.status == "received" and order.lines.get().packs_received == Decimal("1")
    newest = sack.prices.first()  # history is newest-first
    assert (newest.price, newest.source, newest.note) == (
        Decimal("2600.00"), "invoice", "Invoice INV-77")
    assert AuditEntry.objects.get(action="goods.received").after == {
        "lines": 1, "invoice": "INV-77", "price_changes": 1, "purchase_order": order.reference,
    }


@pytest.mark.django_db
def test_partial_deliveries_keep_the_order_open_until_complete(main, supplier, sack, keeper):
    order = ordered(main, supplier, keeper, (sack, 3))
    services.receive_goods(branch=main, supplier=supplier, purchase_order=order, lines=[
                           got(sack, 1, "2500")], actor=keeper)
    order.refresh_from_db()
    assert order.status == "partial" and order.lines.get().packs_received == Decimal("1")
    # the invoice matched the list price: no new history row
    assert sack.prices.count() == 1
    services.receive_goods(branch=main, supplier=supplier, purchase_order=order, lines=[
                           got(sack, 2, "2500")], actor=keeper)
    order.refresh_from_db()
    assert order.status == "received"
    with pytest.raises(ValidationError):  # nothing is expected any more
        services.receive_goods(branch=main, supplier=supplier, purchase_order=order, lines=[
                               got(sack, 1, "2500")], actor=keeper)


@pytest.mark.django_db
def test_a_short_delivery_can_be_closed_with_a_reason(main, supplier, sack, keeper):
    order = ordered(main, supplier, keeper, (sack, 3))
    services.receive_goods(branch=main, supplier=supplier, purchase_order=order, lines=[
                           got(sack, 1, "2500")], actor=keeper)
    # something was received, so it cannot simply be cancelled
    with pytest.raises(ValidationError):
        services.cancel_purchase_order(
            purchase_order=order, reason="x", actor=keeper)
    closed = services.close_purchase_order(
        purchase_order=order, reason="Supplier will not send the rest", actor=keeper)
    assert closed.status == "closed"


@pytest.mark.django_db
def test_a_walk_in_purchase_needs_no_order(main, supplier, eggs, keeper):
    receipt, _ = services.receive_goods(
        branch=main, supplier=supplier, lines=[got(eggs, 2, "450")], actor=keeper
    )
    assert receipt.purchase_order is None and receipt.invoice_number == ""
    line = receipt.lines.get()
    assert (line.ordered_unit_price, stock(
        main, eggs.ingredient).quantity) == (None, Decimal("60"))
    assert stock(main, eggs.ingredient).avg_cost == Decimal(
        "15")  # 450 / 30 eggs


@pytest.mark.django_db
def test_an_invoice_cannot_be_entered_twice(main, supplier, sack, keeper):
    services.receive_goods(
        branch=main, supplier=supplier, lines=[got(sack, 1, "2500")], actor=keeper, invoice_number="INV-1"
    )
    with pytest.raises(ValidationError):
        services.receive_goods(
            branch=main, supplier=supplier, lines=[got(sack, 1, "2500")], actor=keeper, invoice_number="inv-1"
        )
    assert GoodsReceipt.objects.count() == 1
    # and the database refuses it too
    with pytest.raises(IntegrityError), transaction.atomic():
        GoodsReceipt.objects.create(
            branch=main, supplier=supplier, invoice_number="INV-1",
            business_date=date.today(), received_by=keeper,
        )


@pytest.mark.django_db
def test_a_retried_delivery_is_not_received_twice(main, menu, supplier, sack, keeper):
    ref = uuid.uuid4()
    args = dict(branch=main, supplier=supplier, lines=[
                got(sack, 1, "2500")], actor=keeper, client_ref=ref)
    first, created_first = services.receive_goods(**args)
    second, created_second = services.receive_goods(**args)
    assert first.pk == second.pk and (
        created_first, created_second) == (True, False)
    assert stock(main, menu.flour).quantity == Decimal(
        "60000")  # one sack, not two
    other = Supplier.objects.create(
        organization=supplier.organization, name="Other")
    with pytest.raises(ValidationError):
        services.receive_goods(**{**args, "supplier": other})


@pytest.mark.django_db
def test_invalid_deliveries_are_rejected_and_change_nothing(org, main, bole, menu, supplier, sack, eggs, keeper, owner):
    other = Supplier.objects.create(organization=org, name="Other Supplier")
    theirs = services.add_supplier_item(
        supplier=other, ingredient=menu.cheese, pack_quantity=1, pack_unit="kg", price="300", actor=owner
    )
    draft = services.create_purchase_order(
        branch=main, supplier=supplier, actor=keeper, lines=[
            {"supplier_item": sack, "packs": 1}]
    )
    placed = ordered(main, supplier, keeper, (sack, 1))
    base = dict(branch=main, supplier=supplier, lines=[
                got(sack, 1, "2500")], actor=keeper)
    for bad in (
        {"lines": []},
        {"lines": [got(sack, 1, "2500"), got(sack, 2, "2500")]},
        # sold by another supplier
        {"lines": [got(theirs, 1, "300")]},
        {"lines": [got(sack, 0, "2500")]},
        {"lines": [got(sack, "1.2345", "2500")]},
        {"lines": [got(sack, 1, "-1")]},
        {"lines": [got(sack, 1, "10.555")]},
        {"invoice_number": "x" * 61},
        # a draft cannot receive goods
        {"purchase_order": draft},
        # another branch's order
        {"purchase_order": placed, "branch": bole},
        {"purchase_order": placed, "lines": [
            got(eggs, 1, "450")]},  # not on the order
        {"actor": None},
    ):
        with pytest.raises(ValidationError):
            services.receive_goods(**{**base, **bad})
    supplier.is_active = False
    supplier.save()
    with pytest.raises(ValidationError):
        services.receive_goods(**base)
    assert GoodsReceipt.objects.count() == 0
    assert stock(main, menu.flour).quantity == Decimal("10000")
    assert StockMovement.objects.filter(
        reference_type="goods_receipt").count() == 0


@pytest.mark.django_db
def test_receipts_cannot_be_edited_or_deleted(main, supplier, sack, keeper):
    receipt, _ = services.receive_goods(branch=main, supplier=supplier, lines=[
                                        got(sack, 1, "2500")], actor=keeper)
    receipt.notes = "tampered"
    with pytest.raises(AppendOnlyError):
        receipt.save()
    with pytest.raises(AppendOnlyError):
        GoodsReceipt.objects.all().delete()
    line = receipt.lines.get()
    line.packs = Decimal("99")
    with pytest.raises(AppendOnlyError):
        line.save()


@pytest.mark.django_db(transaction=True)
def test_simultaneous_receipts_against_one_order_lose_nothing():
    org = Organization.objects.create(name="Demo Group", slug="demo")
    branch = Branch.objects.create(organization=org, name="Main", code="MAIN")
    flour = Ingredient.objects.create(
        organization=org, name="Flour", base_unit="g")
    owner = User.objects.create_user(
        username="o", password="x-Strong-pass-1", organization=org)
    supplier = Supplier.objects.create(organization=org, name="Abebe Mills")
    sack = services.add_supplier_item(
        supplier=supplier, ingredient=flour, pack_quantity=50, pack_unit="kg", price="2500", actor=owner
    )
    order = ordered(branch, supplier, owner, (sack, 4))

    workers = 4
    barrier = threading.Barrier(workers)
    errors = []

    def worker():
        try:
            barrier.wait()
            services.receive_goods(
                branch=branch, supplier=supplier, purchase_order=order,
                lines=[got(sack, 1, "2500")], actor=owner, client_ref=uuid.uuid4(),
            )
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
    order = PurchaseOrder.objects.get(pk=order.pk)
    assert order.status == "received" and order.lines.get().packs_received == Decimal("4")
    assert BranchStock.objects.get(
        branch=branch, ingredient=flour).quantity == Decimal("200000")
