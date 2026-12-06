from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.money import quantize_qty

from .models import BranchStock, CountStatus, MovementType, StockCount, StockCountLine
from .services import record_movement
from .units import factor
from apps.audit import services as audit


@transaction.atomic
def start_count(*, branch, actor, notes=""):
    if not branch.is_active:
        raise ValidationError("This branch is not active.")
    if len(notes.strip()) > 255:
        raise ValidationError("Notes are limited to 255 characters.")
    message = "A stock count is already open at this branch. Post or cancel it first."
    if StockCount.objects.filter(branch=branch, status=CountStatus.OPEN).exists():
        raise ValidationError(message)
    try:
        with transaction.atomic():  # savepoint: a lost race must not poison the outer transaction
            return StockCount.objects.create(branch=branch, started_by=actor, notes=notes.strip())
    except IntegrityError:
        raise ValidationError(message)


@transaction.atomic
def record_count(*, count, ingredient, quantity, actor, unit=None):
    """Record (or replace) what was physically counted for one ingredient."""
    # Locking the count serializes everyone entering lines for it.
    count = (
        StockCount.objects.select_for_update(
            of=("self",)).select_related("branch").get(pk=count.pk)
    )
    if count.status != CountStatus.OPEN:
        raise ValidationError("This stock count is no longer open.")
    if ingredient.organization_id != count.branch.organization_id:
        raise ValidationError(
            "Ingredient belongs to a different organization.")
    if not ingredient.is_active:
        raise ValidationError(f"{ingredient.name} is inactive.")

    quantity = Decimal(quantity)
    if unit:
        quantity = quantity * factor(unit, ingredient.base_unit)
    counted = quantize_qty(quantity)
    if counted != quantity:
        raise ValidationError("Quantities allow at most 3 decimal places.")
    if counted < 0:
        raise ValidationError("A counted quantity cannot be negative.")

    row = BranchStock.objects.filter(
        branch=count.branch, ingredient=ingredient).first()
    expected = row.quantity if row else Decimal(0)
    now = timezone.now()

    line = count.lines.filter(ingredient=ingredient).first()
    if line is None:
        return StockCountLine.objects.create(
            count=count, ingredient=ingredient, counted_quantity=counted,
            expected_quantity=expected, counted_by=actor, counted_at=now,
        )
    line.counted_quantity, line.expected_quantity = counted, expected
    line.counted_by, line.counted_at = actor, now
    line.times_counted += 1
    line.save(
        update_fields=[
            "counted_quantity", "expected_quantity", "counted_by", "counted_at",
            "times_counted", "updated_at",
        ]
    )
    return line


@transaction.atomic
def post_count(*, count, actor):
    """Turn each line's difference into a count_correction movement."""
    count = (
        StockCount.objects.select_for_update(
            of=("self",)).select_related("branch").get(pk=count.pk)
    )
    if count.status != CountStatus.OPEN:
        raise ValidationError("This stock count is no longer open.")
    lines = list(count.lines.select_related(
        "ingredient").order_by("ingredient_id"))
    if not lines:
        raise ValidationError("Nothing has been counted yet.")

    # Fixed ingredient order, for the same deadlock-avoidance reason as send_to_kitchen.
    for line in lines:
        difference = line.counted_quantity - line.expected_quantity
        if difference == 0:
            continue  # an exact count needs no entry in the ledger
        line.movement = record_movement(
            branch=count.branch, ingredient=line.ingredient,
            movement_type=MovementType.COUNT_CORRECTION, quantity_delta=difference,
            reason=f"Stock count #{count.pk}", reference_type="stock_count",
            reference_id=count.public_id, actor=actor,
        )
        line.save(update_fields=["movement", "updated_at"])

    count.status = CountStatus.POSTED
    count.posted_by = actor
    count.posted_at = timezone.now()
    count.save(update_fields=["status", "posted_by",
               "posted_at", "updated_at"])
    audit.record(
        action="stock_count.posted", actor=actor, branch=count.branch, obj=count,
        summary=f"Stock count posted ({len(lines)} items counted)",
        after={"lines": len(lines), "corrections": sum(
            1 for line in lines if line.movement_id)},
    )
    return count


@transaction.atomic
def cancel_count(*, count, actor=None):
    count = StockCount.objects.select_for_update().get(pk=count.pk)
    if count.status != CountStatus.OPEN:
        raise ValidationError("This stock count is no longer open.")
    count.status = CountStatus.CANCELLED
    count.save(update_fields=["status", "updated_at"])
    audit.record(
        action="stock_count.cancelled", actor=actor, branch=count.branch, obj=count,
        summary="Stock count cancelled",
    )
    return count
