from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.core.money import quantize_money
from apps.orders import services as order_services
from apps.orders.models import OrderStatus, PaymentStatus
from apps.tenancy.business_day import business_date

from apps.audit import services as audit
from .models import Refund

from .models import DrawerSession, Payment, PaymentMethod

PAYABLE = {
    OrderStatus.AWAITING_PAYMENT, OrderStatus.IN_KITCHEN, OrderStatus.READY, OrderStatus.SERVED,
}


def _money(value, label):
    value = Decimal(value)
    rounded = quantize_money(value)
    if rounded != value:
        raise ValidationError(f"{label} allows at most 2 decimal places.")
    return rounded


# ---------- the cash drawer ----------

@transaction.atomic
def open_drawer(*, branch, cashier, opening_float=0, notes=""):
    if not branch.is_active:
        raise ValidationError("This branch is not active.")
    opening_float = _money(opening_float, "Opening float")
    if opening_float < 0:
        raise ValidationError("The opening float cannot be negative.")
    if len(notes.strip()) > 255:
        raise ValidationError("Notes are limited to 255 characters.")
    message = "You already have an open drawer. Close it first."
    if DrawerSession.objects.filter(cashier=cashier, closed_at__isnull=True).exists():
        raise ValidationError(message)
    try:
        with transaction.atomic():  # savepoint, so a lost race does not poison the outer transaction
            return DrawerSession.objects.create(
                branch=branch, cashier=cashier, opening_float=opening_float, notes=notes.strip()
            )
    except IntegrityError:
        raise ValidationError(message)


@transaction.atomic
def close_drawer(*, drawer, counted_cash, actor=None, notes=""):
    # Lock the drawer: a cash payment arriving at this instant either lands before
    # the close (and is counted in the expected total) or is refused after it.
    drawer = DrawerSession.objects.select_for_update().get(pk=drawer.pk)
    if drawer.closed_at is not None:
        raise ValidationError("This drawer is already closed.")
    counted_cash = _money(counted_cash, "Counted cash")
    if counted_cash < 0:
        raise ValidationError("Counted cash cannot be negative.")
    if len(notes.strip()) > 255:
        raise ValidationError("Notes are limited to 255 characters.")

    cash_taken = (
        Payment.objects.filter(drawer=drawer, method=PaymentMethod.CASH)
        .aggregate(total=Sum("amount"))["total"]
        or Decimal(0)
    )
    cash_refunded = (
        Refund.objects.filter(drawer=drawer, method=PaymentMethod.CASH)
        .aggregate(total=Sum("amount"))["total"]
        or Decimal(0)
    )
    drawer.expected_cash = drawer.opening_float + cash_taken - cash_refunded
    drawer.counted_cash = counted_cash
    drawer.variance = counted_cash - drawer.expected_cash
    drawer.closed_at = timezone.now()
    drawer.notes = notes.strip() or drawer.notes
    drawer.save(
        update_fields=[
            "expected_cash", "counted_cash", "variance", "closed_at", "notes", "updated_at",
        ]
    )
    return drawer


# ---------- taking payment ----------

@transaction.atomic
def record_payment(
    *, order, method, amount, actor, tendered=None, reference="", client_ref=None
):
    """Returns (payment, created). Repeating a client_ref returns the original payment."""
    if actor is None:
        raise ValidationError("A payment must be recorded by a person.")
    try:
        method = PaymentMethod(method)
    except ValueError:
        raise ValidationError("Unknown payment method.")
    amount = _money(amount, "Amount")
    if amount <= 0:
        raise ValidationError("The amount must be greater than zero.")
    reference = (reference or "").strip()
    if len(reference) > 64:
        raise ValidationError("The reference is limited to 64 characters.")

    # Everything below happens while we hold the order's row lock, so a second
    # payment for the same order waits here and then sees the updated balance.
    order = order_services.lock_order(order)

    if client_ref:
        existing = Payment.objects.filter(
            branch=order.branch, client_ref=client_ref).first()
        if existing:
            if (
                existing.order_id != order.id
                or existing.amount != amount
                or existing.method != method
            ):
                raise ValidationError(
                    "This client reference was already used for a different payment.")
            return existing, False

    if order.status not in PAYABLE:
        raise ValidationError(
            f"A {order.get_status_display().lower()} order cannot be paid.")
    net_paid = order.amount_paid - order.amount_refunded
    due = order.total - net_paid
    if due <= 0:
        raise ValidationError("This order is already fully paid.")
    if amount > due:
        raise ValidationError(f"The amount exceeds the balance due ({due}).")

    drawer = None
    if method == PaymentMethod.CASH:
        tendered = amount if tendered is None else _money(
            tendered, "Tendered amount")
        if tendered < amount:
            raise ValidationError(
                "The cash handed over is less than the amount.")
        drawer = (
            DrawerSession.objects.select_for_update()
            .filter(cashier=actor, branch=order.branch, closed_at__isnull=True)
            .first()
        )
        if drawer is None:
            raise ValidationError("Open your cash drawer before taking cash.")
        reference = ""
    else:
        if tendered is not None and _money(tendered, "Tendered amount") != amount:
            raise ValidationError(
                "Card and mobile payments must be for the exact amount.")
        tendered = amount
        if not reference:
            raise ValidationError(
                "A reference (approval code or transaction id) is required.")
        if Payment.objects.filter(method=method, reference=reference).exists():
            raise ValidationError("This reference has already been used.")

    try:
        with transaction.atomic():
            payment = Payment.objects.create(
                order=order, branch=order.branch, business_date=business_date(
                    order.branch),
                method=method, amount=amount, tendered=tendered, reference=reference,
                drawer=drawer, received_by=actor, client_ref=client_ref,
            )
    except IntegrityError:  # e.g. two orders racing to use one transfer reference
        raise ValidationError(
            "This payment conflicts with an existing record.")

    order.amount_paid = order.amount_paid + amount
    order_services.sync_payment_status(order)
    order.save(update_fields=["amount_paid", "payment_status", "updated_at"])
    order_services.log_event(order, "payment", actor,
                             message=f"{method.label} {amount}")

    if order.status == OrderStatus.AWAITING_PAYMENT and order.payment_status == PaymentStatus.PAID:
        order_services.release_paid_order(order=order, actor=actor)
    return payment, True


@transaction.atomic
def issue_refund(*, order, method, amount, reason, actor, reference="", client_ref=None):
    """Returns (refund, created). Repeating a client_ref returns the original refund."""
    if actor is None:
        raise ValidationError("A refund must be issued by a person.")
    try:
        method = PaymentMethod(method)
    except ValueError:
        raise ValidationError("Unknown payment method.")
    amount = _money(amount, "Amount")
    if amount <= 0:
        raise ValidationError("The amount must be greater than zero.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required for a refund.")
    if len(reason) > 255:
        raise ValidationError("The reason is limited to 255 characters.")
    reference = (reference or "").strip()
    if len(reference) > 64:
        raise ValidationError("The reference is limited to 64 characters.")

    order = order_services.lock_order(order)

    if client_ref:
        existing = Refund.objects.filter(
            branch=order.branch, client_ref=client_ref).first()
        if existing:
            if existing.order_id != order.id or existing.amount != amount or existing.method != method:
                raise ValidationError(
                    "This client reference was already used for a different refund.")
            return existing, False

    due = order.refund_due
    if due <= 0:
        raise ValidationError("Nothing is due back on this order.")
    if amount > due:
        raise ValidationError(f"The amount exceeds the refund due ({due}).")

    paid_this_way = (
        Payment.objects.filter(order=order, method=method).aggregate(
            total=Sum("amount"))["total"]
        or Decimal(0)
    )
    refunded_this_way = (
        Refund.objects.filter(order=order, method=method).aggregate(
            total=Sum("amount"))["total"]
        or Decimal(0)
    )
    available = paid_this_way - refunded_this_way
    if amount > available:
        raise ValidationError(
            f"Only {available} was paid by {method.label.lower()}, so only that much can go back that way."
        )

    drawer = None
    if method == PaymentMethod.CASH:
        drawer = (
            DrawerSession.objects.select_for_update()
            .filter(cashier=actor, branch=order.branch, closed_at__isnull=True)
            .first()
        )
        if drawer is None:
            raise ValidationError(
                "Open your cash drawer before paying cash out.")
        reference = ""
    else:
        if not reference:
            raise ValidationError(
                "A reference (the provider's reversal id) is required.")
        if Refund.objects.filter(method=method, reference=reference).exists():
            raise ValidationError("This reference has already been used.")

    try:
        with transaction.atomic():
            refund = Refund.objects.create(
                order=order, branch=order.branch, business_date=business_date(
                    order.branch),
                method=method, amount=amount, reason=reason, reference=reference,
                drawer=drawer, issued_by=actor, client_ref=client_ref,
            )
    except IntegrityError:
        raise ValidationError("This refund conflicts with an existing record.")

    order.amount_refunded = order.amount_refunded + amount
    order_services.sync_payment_status(order)
    order.save(update_fields=["amount_refunded",
               "payment_status", "updated_at"])
    order_services.log_event(order, "refund", actor,
                             message=f"{method.label} {amount}: {reason}")
    audit.record(
        action="refund.issued", actor=actor, branch=order.branch, obj=order,
        summary=f"Refund of {amount} on order #{order.number}",
        after={"method": method.value, "amount": amount, "reason": reason},
    )
    return refund, True
