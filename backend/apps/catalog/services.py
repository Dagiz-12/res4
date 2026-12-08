from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.audit import services as audit
from apps.core.money import quantize_money

from .models import BranchMenuItem, MenuItem


def _exact(value, label):
    value = Decimal(value)
    if quantize_money(value) != value:
        raise ValidationError(f"{label} allows at most 2 decimal places.")
    return quantize_money(value)


@transaction.atomic
def set_branch_price(*, branch, menu_item, price, expected_current_price, reason, actor):
    """Set one branch's price for an item. `expected_current_price` is the price the
    caller was looking at; if it changed in the meantime the request is refused."""
    if actor is None:
        raise ValidationError("A price change must be made by a person.")
    if menu_item.organization_id != branch.organization_id:
        raise ValidationError(
            "Menu item and branch belong to different organizations.")
    price = _exact(price, "Price")
    expected = _exact(expected_current_price, "Expected current price")
    if price < 0:
        raise ValidationError("A price cannot be negative.")
    reason = reason.strip()
    if not reason:
        raise ValidationError("A reason is required.")
    if len(reason) > 255:
        raise ValidationError("The reason is limited to 255 characters.")

    BranchMenuItem.objects.get_or_create(branch=branch, menu_item=menu_item)
    entry = BranchMenuItem.objects.select_for_update().get(
        branch=branch, menu_item=menu_item)
    base_price = MenuItem.objects.values_list(
        "base_price", flat=True).get(pk=menu_item.pk)
    current = entry.price if entry.price is not None else base_price

    if current != expected:
        raise ValidationError(
            f"The price changed since you looked at it (it is {current} now). Review it and try again."
        )
    if price == current:
        raise ValidationError("That is already the price at this branch.")

    entry.price = price
    entry.save(update_fields=["price", "updated_at"])
    audit.record(
        action="menu_price.changed", actor=actor, branch=branch, obj=menu_item,
        summary=f"{menu_item.name} at {branch.name}: {current} to {price}",
        before={"price": current}, after={"price": price, "reason": reason},
    )
    return entry
