from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.core.money import quantize_cost, quantize_qty

from .models import (
    INCOMING_TYPES, OUTGOING_TYPES, BranchStock, MovementType, StockMovement,
)
from .units import factor

# Movements that bring stock in at a NEW price and therefore change the average.
PRICED_INCOMING = {MovementType.PURCHASE_RECEIPT, MovementType.TRANSFER_IN}


def _exact_quantity(value):
    value = Decimal(value)
    rounded = quantize_qty(value)
    if rounded != value:
        raise ValidationError("Quantities allow at most 3 decimal places.")
    return rounded


def _locked_stock(branch, ingredient):
    BranchStock.objects.get_or_create(branch=branch, ingredient=ingredient)
    # Row lock: a second transaction touching the same stock row waits here
    # until this one commits, so two sales can never both read the same old quantity.
    return BranchStock.objects.select_for_update().get(branch=branch, ingredient=ingredient)


@transaction.atomic
def record_movement(
    *, branch, ingredient, movement_type, quantity_delta, unit_cost=None,
    reason="", reference_type="", reference_id="", actor=None,
):
    movement_type = MovementType(movement_type)
    delta = _exact_quantity(quantity_delta)

    if delta == 0:
        raise ValidationError("Quantity cannot be zero.")
    if movement_type in INCOMING_TYPES and delta < 0:
        raise ValidationError(f"{movement_type.label} must add stock.")
    if movement_type in OUTGOING_TYPES and delta > 0:
        raise ValidationError(f"{movement_type.label} must remove stock.")
    if ingredient.organization_id != branch.organization_id:
        raise ValidationError(
            "Ingredient and branch belong to different organizations.")

    stock = _locked_stock(branch, ingredient)
    old_qty, old_avg = stock.quantity, stock.avg_cost
    new_qty = old_qty + delta

    if movement_type in PRICED_INCOMING:
        if unit_cost is None:
            raise ValidationError("A unit cost is required for this movement.")
        cost = quantize_cost(Decimal(unit_cost))
        if cost < 0:
            raise ValidationError("Unit cost cannot be negative.")
        if old_qty <= 0:
            # Empty or negative stock has no meaningful average: start fresh.
            new_avg = cost
        else:
            new_avg = quantize_cost(
                (old_qty * old_avg + delta * cost) / new_qty)
    else:
        # Everything else moves stock at the current average and leaves it unchanged.
        cost = old_avg
        new_avg = old_avg

    movement = StockMovement.objects.create(
        branch=branch,
        ingredient=ingredient,
        movement_type=movement_type,
        quantity_delta=delta,
        unit_cost=cost,
        balance_after=new_qty,
        avg_cost_after=new_avg,
        reason=reason.strip(),
        reference_type=reference_type,
        reference_id=str(reference_id),
        created_by=actor,
    )
    stock.quantity = new_qty
    stock.avg_cost = new_avg
    stock.save(update_fields=["quantity", "avg_cost", "updated_at"])
    return movement


def receive_stock(
    *, branch, ingredient, quantity, unit_cost, unit=None,
    actor=None, reason="", reference_type="", reference_id="",
):
    """Record a delivery. `quantity` and `unit_cost` are in `unit` if given
    (e.g. 2 kg at 90 per kg), otherwise in the ingredient's base unit."""
    quantity, unit_cost = Decimal(quantity), Decimal(unit_cost)
    if quantity <= 0:
        raise ValidationError("Received quantity must be positive.")
    if unit:
        multiplier = factor(unit, ingredient.base_unit)
        quantity = quantity * multiplier
        unit_cost = unit_cost / multiplier
    return record_movement(
        branch=branch, ingredient=ingredient,
        movement_type=MovementType.PURCHASE_RECEIPT,
        quantity_delta=quantity, unit_cost=unit_cost,
        reason=reason, reference_type=reference_type, reference_id=reference_id, actor=actor,
    )


def record_waste(*, branch, ingredient, quantity, reason, actor=None):
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise ValidationError("Wasted quantity must be positive.")
    if not reason.strip():
        raise ValidationError("A reason is required for waste.")
    return record_movement(
        branch=branch, ingredient=ingredient, movement_type=MovementType.WASTE,
        quantity_delta=-quantity, reason=reason, actor=actor,
    )


def adjust_stock(*, branch, ingredient, quantity_delta, reason, actor=None):
    if not reason.strip():
        raise ValidationError("A reason is required for adjustments.")
    return record_movement(
        branch=branch, ingredient=ingredient, movement_type=MovementType.ADJUSTMENT,
        quantity_delta=quantity_delta, reason=reason, actor=actor,
    )
