from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit import services as audit
from apps.core.money import quantize_cost, quantize_qty
from apps.inventory import services as inventory
from apps.inventory.units import factor
from apps.tenancy.business_day import business_date

from .models import (
    GoodsReceipt, GoodsReceiptLine, PriceSource, PurchaseOrder, PurchaseOrderLine, PurchaseStatus,
    SupplierItem, SupplierPrice,
)

TWO_PLACES = Decimal("0.01")
THREE_PLACES = Decimal("0.001")
RATIO = Decimal("0.0001")


def _exact(value, places, message):
    value = Decimal(value)
    rounded = value.quantize(places)
    if rounded != value:
        raise ValidationError(message)
    return rounded


def _money(value, label):
    return _exact(value, TWO_PLACES, f"{label} allows at most 2 decimal places.")


def _short(text, limit, label):
    text = (text or "").strip()
    if len(text) > limit:
        raise ValidationError(f"{label} is limited to {limit} characters.")
    return text


def current_price(supplier_item):
    return supplier_item.prices.order_by("-id").first()


def _append_price(item, price, source, note, actor, previous):
    row = SupplierPrice.objects.create(
        supplier_item=item, price=price, source=source, note=note, recorded_by=actor
    )
    change = None
    if previous is not None and previous.price > 0:
        change = ((price - previous.price) /
                  previous.price).quantize(RATIO, ROUND_HALF_UP)
    audit.record(
        action="supplier_price.changed", actor=actor, organization=item.supplier.organization,
        obj=item, summary=(
            f"{item.supplier.name} / {item.ingredient.name}: "
            f"{previous.price if previous else 'new'} to {price} ({source})"
        ),
        before={"price": previous.price} if previous else None,
        after={"price": price, "change_pct": change, "source": source},
    )
    return row


def _lock_order(purchase_order):
    return (
        PurchaseOrder.objects.select_for_update(of=("self",))
        .select_related("branch", "supplier")
        .get(pk=purchase_order.pk)
    )


# ---------- supplier items and prices ----------

@transaction.atomic
def add_supplier_item(*, supplier, ingredient, pack_quantity, pack_unit, price, actor, description=""):
    if actor is None:
        raise ValidationError("This must be done by a person.")
    if not supplier.is_active:
        raise ValidationError("This supplier is not active.")
    if ingredient.organization_id != supplier.organization_id:
        raise ValidationError(
            "Ingredient and supplier belong to different organizations.")
    if not ingredient.is_active:
        raise ValidationError(f"{ingredient.name} is inactive.")
    pack_quantity = _exact(pack_quantity, THREE_PLACES,
                           "The pack size allows at most 3 decimal places.")
    if pack_quantity <= 0:
        raise ValidationError("The pack size must be greater than zero.")
    # rejects unknown or incompatible units
    base_per_pack = pack_quantity * factor(pack_unit, ingredient.base_unit)
    if quantize_qty(base_per_pack) != base_per_pack:
        raise ValidationError(
            f"A pack must be a whole number of thousandths of a {ingredient.base_unit}.")
    price = _money(price, "The price")
    if price < 0:
        raise ValidationError("A price cannot be negative.")
    description = _short(description, 200, "The description")

    try:
        with transaction.atomic():  # a savepoint: a duplicate must not poison the outer transaction
            item = SupplierItem.objects.create(
                supplier=supplier, ingredient=ingredient, description=description,
                pack_quantity=pack_quantity, pack_unit=pack_unit,
            )
    except IntegrityError:
        raise ValidationError(
            "This supplier already has that ingredient in that pack size.")
    SupplierPrice.objects.create(
        supplier_item=item, price=price, source=PriceSource.MANUAL, note="Initial price", recorded_by=actor
    )
    audit.record(
        action="supplier_item.created", actor=actor, organization=supplier.organization, obj=item,
        summary=f"{ingredient.name} ({pack_quantity} {pack_unit}) added to {supplier.name} at {price}",
        after={"price": price, "pack": f"{pack_quantity} {pack_unit}"},
    )
    return item


@transaction.atomic
def set_price(*, supplier_item, price, actor, note=""):
    if actor is None:
        raise ValidationError("This must be done by a person.")
    item = (
        SupplierItem.objects.select_for_update(of=("self",))
        .select_related("supplier", "ingredient")
        .get(pk=supplier_item.pk)
    )
    if not item.is_active or not item.supplier.is_active:
        raise ValidationError("This item is not active.")
    price = _money(price, "The price")
    if price < 0:
        raise ValidationError("A price cannot be negative.")
    note = _short(note, 255, "The note")
    previous = current_price(item)
    if previous is not None and previous.price == price:
        raise ValidationError("That is already the current price.")
    return _append_price(item, price, PriceSource.MANUAL, note, actor, previous)


# ---------- purchase orders ----------

@transaction.atomic
def create_purchase_order(*, branch, supplier, lines, actor, expected_at=None, notes=""):
    """`lines` is a list of {"supplier_item": SupplierItem, "packs": ...}."""
    if actor is None:
        raise ValidationError("This must be done by a person.")
    if not branch.is_active:
        raise ValidationError("This branch is not active.")
    if supplier.organization_id != branch.organization_id:
        raise ValidationError(
            "Supplier and branch belong to different organizations.")
    if not supplier.is_active:
        raise ValidationError("This supplier is not active.")
    if not lines:
        raise ValidationError("A purchase order needs at least one item.")
    notes = _short(notes, 255, "The notes")
    if expected_at is not None and expected_at < business_date(branch):
        raise ValidationError("The expected date cannot be in the past.")

    prepared, seen = [], set()
    for entry in lines:
        item = entry["supplier_item"]
        name = item.ingredient.name
        if item.supplier_id != supplier.id:
            raise ValidationError(f"{name} is not sold by {supplier.name}.")
        if not item.is_active:
            raise ValidationError(
                f"{name} is no longer sold by this supplier.")
        if item.pk in seen:
            raise ValidationError(
                f"{name} appears twice; combine the amounts.")
        seen.add(item.pk)
        packs = _exact(entry["packs"], THREE_PLACES,
                       f"{name}: at most 3 decimal places.")
        if packs <= 0:
            raise ValidationError(
                f"{name}: the quantity must be greater than zero.")
        price = current_price(item)
        if price is None:
            raise ValidationError(f"{name} has no price yet.")
        prepared.append((item, packs, price.price))

    order = PurchaseOrder.objects.create(
        branch=branch, supplier=supplier, expected_at=expected_at, notes=notes, created_by=actor
    )
    PurchaseOrderLine.objects.bulk_create(
        [
            PurchaseOrderLine(purchase_order=order, supplier_item=item,
                              packs_ordered=packs, unit_price=price)
            for item, packs, price in prepared
        ]
    )
    audit.record(
        action="purchase_order.created", actor=actor, branch=branch, obj=order,
        summary=f"{order.reference} drafted for {supplier.name} ({len(prepared)} items)",
    )
    return order


@transaction.atomic
def place_order(*, purchase_order, actor):
    if actor is None:
        raise ValidationError("This must be done by a person.")
    order = _lock_order(purchase_order)
    if order.status != PurchaseStatus.DRAFT:
        raise ValidationError("Only a draft order can be placed.")
    if not order.supplier.is_active:
        raise ValidationError("This supplier is not active.")
    # A draft can sit for days, so the quote is refreshed at the moment of ordering.
    repriced = 0
    for line in order.lines.select_related("supplier_item__ingredient"):
        if not line.supplier_item.is_active:
            raise ValidationError(
                f"{line.supplier_item.ingredient.name} is no longer sold by this supplier.")
        price = current_price(line.supplier_item)
        if price.price != line.unit_price:
            line.unit_price = price.price
            line.save(update_fields=["unit_price", "updated_at"])
            repriced += 1
    order.status = PurchaseStatus.ORDERED
    order.ordered_by = actor
    order.ordered_at = timezone.now()
    order.save(update_fields=["status", "ordered_by",
               "ordered_at", "updated_at"])
    audit.record(
        action="purchase_order.placed", actor=actor, branch=order.branch, obj=order,
        summary=f"{order.reference} placed with {order.supplier.name}", after={"repriced_lines": repriced},
    )
    return order


@transaction.atomic
def cancel_purchase_order(*, purchase_order, reason, actor):
    order = _lock_order(purchase_order)
    reason = _short(reason, 255, "The reason")
    if not reason:
        raise ValidationError("A reason is required.")
    if order.status not in (PurchaseStatus.DRAFT, PurchaseStatus.ORDERED):
        raise ValidationError(
            "Only an order with nothing received can be cancelled. Close it instead.")
    order.status = PurchaseStatus.CANCELLED
    order.closed_reason = reason
    order.save(update_fields=["status", "closed_reason", "updated_at"])
    audit.record(
        action="purchase_order.cancelled", actor=actor, branch=order.branch, obj=order,
        summary=f"{order.reference} cancelled", after={"reason": reason},
    )
    return order


@transaction.atomic
def close_purchase_order(*, purchase_order, reason, actor):
    """The supplier will not deliver the rest: stop waiting for it."""
    order = _lock_order(purchase_order)
    reason = _short(reason, 255, "The reason")
    if not reason:
        raise ValidationError("A reason is required.")
    if order.status not in (PurchaseStatus.ORDERED, PurchaseStatus.PARTIAL):
        raise ValidationError("Only an open order can be closed.")
    order.status = PurchaseStatus.CLOSED
    order.closed_reason = reason
    order.save(update_fields=["status", "closed_reason", "updated_at"])
    audit.record(
        action="purchase_order.closed", actor=actor, branch=order.branch, obj=order,
        summary=f"{order.reference} closed short", after={"reason": reason},
    )
    return order


# ---------- receiving ----------

@transaction.atomic
def receive_goods(
    *, branch, supplier, lines, actor, purchase_order=None, invoice_number="", notes="", client_ref=None
):
    """Record a delivery. `lines` is a list of
    {"supplier_item": SupplierItem, "packs": ..., "unit_price": ...} where unit_price is
    what the INVOICE charged per pack. Returns (receipt, created)."""
    if actor is None:
        raise ValidationError("A delivery must be recorded by a person.")
    if not branch.is_active:
        raise ValidationError("This branch is not active.")
    if supplier.organization_id != branch.organization_id:
        raise ValidationError(
            "Supplier and branch belong to different organizations.")
    invoice_number = _short(invoice_number, 60, "The invoice number").upper()
    notes = _short(notes, 255, "The notes")

    if client_ref:
        existing = GoodsReceipt.objects.filter(
            branch=branch, client_ref=client_ref).first()
        if existing:
            if existing.supplier_id != supplier.id or (
                purchase_order is not None and existing.purchase_order_id != purchase_order.pk
            ):
                raise ValidationError(
                    "This client reference was already used for a different delivery.")
            return existing, False

    if not supplier.is_active:
        raise ValidationError("This supplier is not active.")
    if not lines:
        raise ValidationError("A delivery needs at least one item.")
    if invoice_number and GoodsReceipt.objects.filter(supplier=supplier, invoice_number=invoice_number).exists():
        raise ValidationError(
            "This invoice number has already been recorded for this supplier.")

    order, order_lines = None, {}
    if purchase_order is not None:
        # serializes everyone receiving against this order
        order = _lock_order(purchase_order)
        if order.branch_id != branch.id or order.supplier_id != supplier.id:
            raise ValidationError(
                "This purchase order is for a different branch or supplier.")
        if order.status not in (PurchaseStatus.ORDERED, PurchaseStatus.PARTIAL):
            raise ValidationError(
                f"A {order.get_status_display().lower()} purchase order cannot receive goods.")
        order_lines = {
            line.supplier_item_id: line for line in order.lines.all()}

    prepared, seen = [], set()
    for entry in lines:
        item = entry["supplier_item"]
        name = item.ingredient.name
        if item.supplier_id != supplier.id:
            raise ValidationError(f"{name} is not sold by {supplier.name}.")
        if not item.is_active:
            raise ValidationError(
                f"{name} is no longer sold by this supplier.")
        if item.pk in seen:
            raise ValidationError(
                f"{name} appears twice; combine the amounts.")
        seen.add(item.pk)
        packs = _exact(entry["packs"], THREE_PLACES,
                       f"{name}: at most 3 decimal places.")
        if packs <= 0:
            raise ValidationError(
                f"{name}: the quantity must be greater than zero.")
        price = _money(entry["unit_price"], f"{name}: the price")
        if price < 0:
            raise ValidationError(f"{name}: a price cannot be negative.")
        base_per_pack = item.base_units_per_pack
        base_quantity = packs * base_per_pack
        if quantize_qty(base_quantity) != base_quantity:
            raise ValidationError(
                f"{name}: that quantity does not convert to whole thousandths of a unit.")
        order_line = None
        if order is not None:
            order_line = order_lines.get(item.pk)
            if order_line is None:
                raise ValidationError(f"{name} is not on this purchase order.")
        prepared.append(
            {
                "item": item, "packs": packs, "price": price, "base": base_quantity,
                "unit_cost": quantize_cost(price / base_per_pack), "order_line": order_line,
            }
        )

    try:
        with transaction.atomic():
            receipt = GoodsReceipt.objects.create(
                branch=branch, supplier=supplier, purchase_order=order, invoice_number=invoice_number,
                notes=notes, business_date=business_date(branch), received_by=actor, client_ref=client_ref,
            )
    except IntegrityError:
        existing = GoodsReceipt.objects.filter(
            branch=branch, client_ref=client_ref).first() if client_ref else None
        if existing:
            return existing, False
        raise ValidationError(
            "This invoice number has already been recorded for this supplier.")

    # Fixed ingredient order, for the same deadlock-avoidance reason as everywhere else.
    prepared.sort(key=lambda step: step["item"].ingredient_id)
    price_changes = 0
    for step in prepared:
        item, order_line = step["item"], step["order_line"]
        movement = inventory.receive_stock(
            branch=branch, ingredient=item.ingredient, quantity=step[
                "base"], unit_cost=step["unit_cost"],
            actor=actor, reason=f"Delivery from {supplier.name}", reference_type="goods_receipt",
            reference_id=receipt.public_id,
        )
        GoodsReceiptLine.objects.create(
            receipt=receipt, supplier_item=item, po_line=order_line, packs=step["packs"],
            unit_price=step["price"],
            ordered_unit_price=order_line.unit_price if order_line is not None else None,
            movement=movement,
        )
        # What the supplier really charged becomes part of the price history.
        previous = current_price(item)
        if previous is None or previous.price != step["price"]:
            _append_price(
                item, step["price"], PriceSource.INVOICE,
                f"Invoice {invoice_number}" if invoice_number else "Delivery", actor, previous,
            )
            price_changes += 1
        if order_line is not None:
            order_line.packs_received += step["packs"]
            order_line.save(update_fields=["packs_received", "updated_at"])

    if order is not None:
        complete = all(line.packs_received >=
                       line.packs_ordered for line in order.lines.all())
        order.status = PurchaseStatus.RECEIVED if complete else PurchaseStatus.PARTIAL
        order.save(update_fields=["status", "updated_at"])

    audit.record(
        action="goods.received", actor=actor, branch=branch, obj=receipt,
        summary=(
            f"Delivery from {supplier.name}: {len(prepared)} items"
            + (f", invoice {invoice_number}" if invoice_number else "")
        ),
        after={
            "lines": len(prepared), "invoice": invoice_number, "price_changes": price_changes,
            "purchase_order": order.reference if order else None,
        },
    )
    return receipt, True
