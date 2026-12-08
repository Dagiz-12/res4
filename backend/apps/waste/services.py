from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core.money import quantize_cost
from apps.inventory import services as inventory
from apps.inventory.units import factor
from apps.tenancy.business_day import business_date
from apps.audit import services as audit

from .models import WasteReason, WasteRecord

# In the organization's currency. This is a business decision: set the real
# figure per branch with branch.settings["waste_review_threshold"].
DEFAULT_REVIEW_THRESHOLD = Decimal("500")


def review_threshold(branch):
    raw = (branch.settings or {}).get("waste_review_threshold")
    if raw is None:
        return DEFAULT_REVIEW_THRESHOLD
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return DEFAULT_REVIEW_THRESHOLD
    return value if value.is_finite() and value >= 0 else DEFAULT_REVIEW_THRESHOLD


@transaction.atomic
def record_waste(*, branch, ingredient, quantity, reason, actor, note="", unit=None):
    if actor is None:
        raise ValidationError("Waste must be recorded by a person.")
    if not branch.is_active:
        raise ValidationError("This branch is not active.")
    try:
        reason = WasteReason(reason)
    except ValueError:
        raise ValidationError("Unknown waste reason.")
    note = note.strip()
    if len(note) > 200:
        raise ValidationError("The note is limited to 200 characters.")
    if reason == WasteReason.OTHER and not note:
        raise ValidationError("Please describe what happened.")
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise ValidationError("The wasted quantity must be greater than zero.")
    if unit:
        quantity = quantity * factor(unit, ingredient.base_unit)

    description = f"{reason.label}: {note}" if note else reason.label
    movement = inventory.record_waste(
        branch=branch, ingredient=ingredient, quantity=quantity, reason=description, actor=actor
    )

    wasted = -movement.quantity_delta
    cost_known = movement.unit_cost > 0
    cost_total = quantize_cost(wasted * movement.unit_cost)
    return WasteRecord.objects.create(
        branch=branch, ingredient=ingredient, quantity=wasted, reason=reason, note=note,
        unit_cost=movement.unit_cost, cost_total=cost_total, cost_known=cost_known,
        movement=movement, business_date=business_date(branch), recorded_by=actor,
        # An unknown cost is flagged no matter how small the quantity looks.
        needs_review=(
            not cost_known) or cost_total >= review_threshold(branch),
    )


@transaction.atomic
def review_waste(*, record, actor, note=""):
    record = WasteRecord.objects.select_for_update().get(pk=record.pk)
    if record.reviewed_at is not None:
        raise ValidationError("This waste record has already been reviewed.")
    if record.recorded_by_id == actor.pk:
        raise ValidationError("You cannot review waste you recorded yourself.")
    note = note.strip()
    if len(note) > 255:
        raise ValidationError("The review note is limited to 255 characters.")
    record.reviewed_by = actor
    record.reviewed_at = timezone.now()
    record.review_note = note
    record.save(update_fields=["reviewed_by",
                "reviewed_at", "review_note", "updated_at"])
    audit.record(
        action="waste.reviewed", actor=actor, branch=record.branch, obj=record,
        summary=f"Waste of {record.ingredient.name} reviewed",
        after={
            "ingredient": record.ingredient.name, "quantity": record.quantity,
            "reason": record.reason, "review_note": note,
        },
    )
    return record
