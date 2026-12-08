from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.catalog.models import BranchMenuItem
from apps.catalog.pricing import effective_price
from apps.core.money import quantize_cost, quantize_money, quantize_qty
from apps.inventory.models import MovementType, StockMovement
from apps.inventory.services import record_movement
from apps.recipes.costing import current_recipe, gross_per_portion
from apps.tenancy.business_day import business_date
from .policy import PAY_FIRST, payment_mode

from apps.audit import services as audit
from apps.waste import services as waste_services
from apps.waste.models import WasteReason

from .models import (
    Channel, Order, OrderCounter, OrderEvent, OrderLine, OrderStatus, PaymentStatus,
    VoidDisposition, VoidRequest, VoidStatus,
)

from .models import Channel, Order, OrderCounter, OrderEvent, OrderLine, OrderStatus

TRANSITIONS = {
    OrderStatus.DRAFT: {
        OrderStatus.AWAITING_PAYMENT, OrderStatus.IN_KITCHEN, OrderStatus.CANCELLED,
    },
    OrderStatus.AWAITING_PAYMENT: {OrderStatus.IN_KITCHEN, OrderStatus.CANCELLED},
    OrderStatus.IN_KITCHEN: {OrderStatus.READY, OrderStatus.CANCELLED},
    OrderStatus.READY: {OrderStatus.SERVED},
    OrderStatus.SERVED: set(),
    OrderStatus.CANCELLED: set(),
}


# ---------- helpers ----------

def _lock(order):
    """Re-read the order under a row lock; always work with the returned copy.
    `of=("self",)` locks only the order row, not the joined branch/organization."""
    return (
        Order.objects.select_for_update(of=("self",))
        .select_related("branch__organization")
        .get(pk=order.pk)
    )


def _event(order, event_type, actor, *, from_status="", to_status="", message=""):
    OrderEvent.objects.create(
        order=order, event_type=event_type, actor=actor,
        from_status=from_status, to_status=to_status, message=message[:255],
    )


lock_order = _lock
log_event = _event


def _move(order, new_status, actor, event_type, message="", extra_fields=()):
    if new_status not in TRANSITIONS.get(order.status, set()):
        raise ValidationError(
            f"A {order.get_status_display().lower()} order cannot become "
            f"{OrderStatus(new_status).label.lower()}."
        )
    old = order.status
    order.status = new_status
    order.save(update_fields=["status", "updated_at", *extra_fields])
    _event(order, event_type, actor, from_status=old,
           to_status=new_status, message=message)


def _next_number(branch, day):
    counter, _ = OrderCounter.objects.get_or_create(
        branch=branch, business_date=day)
    counter = OrderCounter.objects.select_for_update().get(pk=counter.pk)
    counter.last_number += 1
    counter.save(update_fields=["last_number"])
    return counter.last_number


def _recalculate(order):
    live = order.lines.filter(voided_at__isnull=True)
    gross = sum((line.unit_price * line.quantity for line in live), Decimal(0))
    rate = order.tax_rate
    # ... the rest of the function is unchanged
    if order.prices_include_tax:
        total = quantize_money(gross)
        tax = quantize_money(total * rate / (1 + rate))
        subtotal = total - tax
    else:
        subtotal = quantize_money(gross)
        tax = quantize_money(subtotal * rate)
        total = subtotal + tax
    order.subtotal, order.tax, order.total = subtotal, tax, total
    order.save(update_fields=["subtotal", "tax", "total", "updated_at"])


def _require_draft(order):
    if order.status != OrderStatus.DRAFT:
        raise ValidationError(
            "Items can only be changed while the order is a draft.")


def sync_payment_status(order):
    """Recompute payment_status from the money fields. The caller saves it."""
    net = order.amount_paid - order.amount_refunded
    if order.amount_paid > 0 and order.amount_refunded >= order.amount_paid:
        order.payment_status = PaymentStatus.REFUNDED
    elif order.total > 0 and net >= order.total:
        order.payment_status = PaymentStatus.PAID
    elif net > 0:
        order.payment_status = PaymentStatus.PARTIAL
    else:
        order.payment_status = PaymentStatus.UNPAID


# ---------- creating and editing ----------

@transaction.atomic
def open_order(*, branch, actor, channel, table=None, notes="", client_ref=None):
    """Returns (order, created). Repeating a client_ref returns the original order."""
    channel = Channel(channel)
    if channel == Channel.QR:
        raise ValidationError("QR orders are created by the QR session flow.")
    if not branch.is_active:
        raise ValidationError("This branch is not active.")
    if channel == Channel.WAITER and table is None:
        raise ValidationError("A table is required for table service.")
    if channel == Channel.TAKEAWAY and table is not None:
        raise ValidationError("Takeaway orders have no table.")
    if table is not None and (table.branch_id != branch.id or not table.is_active):
        raise ValidationError("Unknown or inactive table for this branch.")
    if len(notes.strip()) > 255:
        raise ValidationError("Notes are limited to 255 characters.")

    if client_ref:
        existing = Order.objects.filter(
            branch=branch, client_ref=client_ref).first()
        if existing:
            return existing, False

    organization = branch.organization
    day = business_date(branch)
    try:
        with transaction.atomic():  # a savepoint: a lost race must not poison the outer transaction
            order = Order.objects.create(
                branch=branch, table=table, channel=channel, number=_next_number(
                    branch, day),
                business_date=day, created_by=actor,
                waiter=actor if channel == Channel.WAITER else None,
                notes=notes.strip(), client_ref=client_ref,
                tax_rate=organization.default_tax_rate,
                prices_include_tax=organization.prices_include_tax,
            )
    except IntegrityError:
        existing = (
            Order.objects.filter(
                branch=branch, client_ref=client_ref).first() if client_ref else None
        )
        if existing:
            return existing, False
        raise
    _event(order, "created", actor, to_status=OrderStatus.DRAFT)
    return order, True


@transaction.atomic
def add_line(*, order, menu_item, quantity, notes="", actor=None):
    order = _lock(order)
    _require_draft(order)
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 100:
        raise ValidationError("Quantity must be a whole number from 1 to 100.")
    if menu_item.organization_id != order.branch.organization_id:
        raise ValidationError("Menu item belongs to a different organization.")
    if not menu_item.is_active:
        raise ValidationError(f"{menu_item.name} is no longer on the menu.")
    entry = BranchMenuItem.objects.filter(
        branch=order.branch, menu_item=menu_item).first()
    if entry is not None and not entry.is_available:
        raise ValidationError(
            f"{menu_item.name} is not available at this branch.")
    if len(notes.strip()) > 255:
        raise ValidationError("Notes are limited to 255 characters.")

    line = OrderLine.objects.create(
        order=order, menu_item=menu_item, item_name=menu_item.name, quantity=quantity,
        unit_price=effective_price(menu_item, order.branch), notes=notes.strip(),
    )
    _recalculate(order)
    _event(order, "line_added", actor,
           message=f"{quantity} x {menu_item.name}")
    return line


@transaction.atomic
def remove_line(*, order, line, actor=None):
    order = _lock(order)
    _require_draft(order)
    if line.order_id != order.id:
        raise ValidationError("That line belongs to a different order.")
    message = f"{line.quantity} x {line.item_name}"
    line.delete()
    _recalculate(order)
    _event(order, "line_removed", actor, message=message)
    return order


# ---------- the kitchen and stock ----------

@transaction.atomic
def send_to_kitchen(*, order, actor=None):
    """Pay-after orders go straight to the kitchen; pay-first orders wait for payment."""
    order = _lock(order)
    if order.status != OrderStatus.DRAFT:
        raise ValidationError("Only a draft order can be sent to the kitchen.")
    if not order.lines.exists():
        raise ValidationError("Add at least one item first.")
    if payment_mode(order.branch, order.channel) == PAY_FIRST and order.amount_paid < order.total:
        _move(order, OrderStatus.AWAITING_PAYMENT, actor, "awaiting_payment")
        return order
    return _dispatch(order, actor)


@transaction.atomic
def release_paid_order(*, order, actor=None):
    """Called by payments once a held order is fully paid."""
    order = _lock(order)
    if order.status != OrderStatus.AWAITING_PAYMENT:
        return order
    if order.amount_paid < order.total:
        raise ValidationError("The order is not fully paid yet.")
    return _dispatch(order, actor, "Paid in full")


def _dispatch(order, actor, message=""):
    lines = list(order.lines.select_related("menu_item").order_by("id"))
    if not lines:
        raise ValidationError("Add at least one item first.")

    # 1) Plan every deduction. Items without a recipe consume nothing.
    plan = []  # (ingredient, line, quantity)
    for line in lines:
        recipe = current_recipe(line.menu_item)
        if recipe is None:
            continue
        line.recipe_version = recipe.version
        for recipe_line in recipe.lines.select_related("ingredient"):
            amount = quantize_qty(
                gross_per_portion(
                    recipe_line, recipe.yield_portions) * line.quantity
            )
            if amount > 0:
                plan.append((recipe_line.ingredient, line, amount))

    # 2) Execute in a fixed order so two orders can never deadlock on stock rows.
    plan.sort(key=lambda step: (step[0].pk, step[1].pk))
    costs = {line.pk: Decimal(0) for line in lines}
    unknown = set()
    for ingredient, line, amount in plan:
        movement = record_movement(
            branch=order.branch, ingredient=ingredient,
            movement_type=MovementType.SALE_CONSUMPTION, quantity_delta=-amount,
            reason=f"Order #{order.number}", reference_type="order_line",
            reference_id=line.public_id, actor=actor,
        )
        costs[line.pk] += amount * movement.unit_cost
        if movement.unit_cost <= 0:
            unknown.add(line.pk)

    # 3) Freeze what the stock actually cost.
    for line in lines:
        line.cost_total = quantize_cost(costs[line.pk])
        line.cost_known = line.recipe_version is not None and line.pk not in unknown
        line.save(update_fields=["recipe_version",
                  "cost_total", "cost_known", "updated_at"])

    order.sent_at = timezone.now()
    _move(order, OrderStatus.IN_KITCHEN, actor,
          "sent", message, extra_fields=["sent_at"])
    return order


@transaction.atomic
def mark_ready(*, order, actor=None):
    order = _lock(order)
    _move(order, OrderStatus.READY, actor, "ready")
    return order


@transaction.atomic
def mark_served(*, order, actor=None):
    order = _lock(order)
    _move(order, OrderStatus.SERVED, actor, "served")
    return order


@transaction.atomic
def cancel_order(*, order, reason, actor=None):
    order = _lock(order)
    reason = reason.strip()
    if not reason:
        raise ValidationError("A reason is required to cancel an order.")
    if len(reason) > 255:
        raise ValidationError("The reason is limited to 255 characters.")
    if order.status not in (OrderStatus.DRAFT, OrderStatus.AWAITING_PAYMENT, OrderStatus.IN_KITCHEN):
        raise ValidationError(
            "Only draft, awaiting-payment or in-kitchen orders can be cancelled.")

    if order.status == OrderStatus.IN_KITCHEN:
        # Voided items were already put back (or written off) when they were voided.
        line_refs = [
            str(ref)
            for ref in order.lines.filter(voided_at__isnull=True).values_list("public_id", flat=True)
        ]
        consumed = list(
            StockMovement.objects.filter(
                reference_type="order_line", reference_id__in=line_refs,
                movement_type=MovementType.SALE_CONSUMPTION,
            ).select_related("ingredient").order_by("ingredient_id", "id")
        )
        for movement in consumed:
            record_movement(
                branch=order.branch, ingredient=movement.ingredient,
                movement_type=MovementType.SALE_REVERSAL,
                quantity_delta=-movement.quantity_delta,
                reason=f"Order #{order.number} cancelled",
                reference_type="order_line", reference_id=movement.reference_id, actor=actor,
            )

    order.cancelled_reason = reason
    _move(order, OrderStatus.CANCELLED, actor, "cancelled",
          reason, extra_fields=["cancelled_reason"])
    audit.record(
        action="order.cancelled", actor=actor, branch=order.branch, obj=order,
        summary=f"Order #{order.number} cancelled",
        after={"reason": reason, "paid": order.amount_paid,
               "refund_due": order.refund_due},
    )
    return order


VOIDABLE = {OrderStatus.IN_KITCHEN, OrderStatus.READY, OrderStatus.SERVED}


def _live_line(order, line):
    found = order.lines.filter(pk=line.pk).first()
    if found is None:
        raise ValidationError("That item belongs to a different order.")
    if found.voided_at is not None:
        raise ValidationError("That item has already been voided.")
    return found


@transaction.atomic
def request_void(*, order, line, reason, actor):
    if actor is None:
        raise ValidationError("A void request must come from a person.")
    order = _lock(order)
    reason = reason.strip()
    if not reason:
        raise ValidationError("A reason is required.")
    if len(reason) > 255:
        raise ValidationError("The reason is limited to 255 characters.")
    if order.status not in VOIDABLE:
        raise ValidationError(
            "Only items already sent to the kitchen can be voided. Remove items from a draft order instead."
        )
    line = _live_line(order, line)
    message = "A void request for this item is already waiting for approval."
    if line.void_requests.filter(status=VoidStatus.PENDING).exists():
        raise ValidationError(message)
    try:
        with transaction.atomic():
            void_request = VoidRequest.objects.create(
                order=order, line=line, reason=reason, requested_by=actor
            )
    except IntegrityError:
        raise ValidationError(message)
    _event(order, "void_requested", actor,
           message=f"{line.quantity} x {line.item_name}: {reason}")
    audit.record(
        action="void.requested", actor=actor, branch=order.branch, obj=order,
        summary=f"Void requested: {line.quantity} x {line.item_name} on order #{order.number}",
        after={"reason": reason},
    )
    return void_request


@transaction.atomic
def approve_void(*, request, disposition, actor, note=""):
    if actor is None:
        raise ValidationError("A decision must be made by a person.")
    try:
        disposition = VoidDisposition(disposition)
    except ValueError:
        raise ValidationError("Say whether the item was already made.")
    order = _lock(request.order)
    request = (
        VoidRequest.objects.select_for_update(of=("self",))
        .select_related("requested_by")
        .get(pk=request.pk)
    )
    if request.status != VoidStatus.PENDING:
        raise ValidationError("This void request has already been decided.")
    if order.status not in VOIDABLE:
        raise ValidationError("This order can no longer have items voided.")
    line = _live_line(order, request.line)
    if not order.lines.filter(voided_at__isnull=True).exclude(pk=line.pk).exists():
        raise ValidationError(
            "This is the last item on the order. Cancel the order instead.")
    note = note.strip()
    if len(note) > 255:
        raise ValidationError("The note is limited to 255 characters.")

    # Whatever this item took out of stock comes back. If the food was already
    # made, the same ingredients then leave again as waste, so the loss is on record.
    consumed = list(
        StockMovement.objects.filter(
            reference_type="order_line", reference_id=str(line.public_id),
            movement_type=MovementType.SALE_CONSUMPTION,
        ).select_related("ingredient").order_by("ingredient_id", "id")
    )
    for movement in consumed:
        quantity = -movement.quantity_delta
        record_movement(
            branch=order.branch, ingredient=movement.ingredient,
            movement_type=MovementType.SALE_REVERSAL, quantity_delta=quantity,
            reason=f"Order #{order.number}: item voided",
            reference_type="order_line", reference_id=line.public_id, actor=actor,
        )
        if disposition == VoidDisposition.MADE:
            waste_services.record_waste(
                branch=order.branch, ingredient=movement.ingredient, quantity=quantity,
                reason=WasteReason.VOIDED_DISH, note=f"Order #{order.number}: {line.item_name}",
                actor=actor,
            )

    line.voided_at = timezone.now()
    line.save(update_fields=["voided_at", "updated_at"])
    _recalculate(order)
    sync_payment_status(order)
    order.save(update_fields=["payment_status", "updated_at"])

    request.status = VoidStatus.APPROVED
    request.disposition = disposition
    request.decided_by = actor
    request.decided_at = timezone.now()
    request.decision_note = note
    request.save(
        update_fields=["status", "disposition", "decided_by",
                       "decided_at", "decision_note", "updated_at"]
    )
    _event(order, "void_approved", actor,
           message=f"{line.quantity} x {line.item_name} ({disposition.label.lower()})")
    audit.record(
        action="void.approved", actor=actor, branch=order.branch, obj=order,
        summary=f"Void approved: {line.quantity} x {line.item_name} on order #{order.number}",
        after={
            "item": line.item_name, "quantity": line.quantity, "disposition": disposition.value,
            "reason": request.reason, "requested_by": request.requested_by.username,
            "self_approved": request.requested_by_id == actor.pk, "new_total": order.total,
        },
    )
    return request


@transaction.atomic
def reject_void(*, request, actor, note=""):
    if actor is None:
        raise ValidationError("A decision must be made by a person.")
    order = _lock(request.order)
    request = VoidRequest.objects.select_for_update(
        of=("self",)).select_related("line").get(pk=request.pk)
    if request.status != VoidStatus.PENDING:
        raise ValidationError("This void request has already been decided.")
    note = note.strip()
    if len(note) > 255:
        raise ValidationError("The note is limited to 255 characters.")
    request.status = VoidStatus.REJECTED
    request.decided_by = actor
    request.decided_at = timezone.now()
    request.decision_note = note
    request.save(update_fields=["status", "decided_by",
                 "decided_at", "decision_note", "updated_at"])
    _event(order, "void_rejected", actor,
           message=f"{request.line.item_name}: {note}")
    audit.record(
        action="void.rejected", actor=actor, branch=order.branch, obj=order,
        summary=f"Void rejected: {request.line.item_name} on order #{order.number}",
        after={"note": note},
    )
    return request
