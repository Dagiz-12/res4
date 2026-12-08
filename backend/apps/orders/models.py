from django.conf import settings
from django.db import models
from django.db.models import Q, F
from django.db.models.functions import Lower

from apps.core.models import AppendOnlyModel, BaseModel, PublicIDModel, TimeStampedModel
from apps.core.money import MoneyField, UnitCostField
from decimal import Decimal


class Channel(models.TextChoices):
    WAITER = "waiter", "Waiter"
    QR = "qr", "QR code"
    TAKEAWAY = "takeaway", "Takeaway"


class OrderStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    IN_KITCHEN = "in_kitchen", "In kitchen"
    READY = "ready", "Ready"
    SERVED = "served", "Served"
    CANCELLED = "cancelled", "Cancelled"


class PaymentStatus(models.TextChoices):
    UNPAID = "unpaid", "Unpaid"
    PARTIAL = "partial", "Partially paid"
    PAID = "paid", "Paid"


class Table(BaseModel):
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="tables")
    label = models.CharField(max_length=20)
    seats = models.PositiveSmallIntegerField(default=4)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["branch", "label"]
        constraints = [
            models.UniqueConstraint(
                Lower("label"), "branch", name="uniq_table_label_per_branch"),
        ]

    def __str__(self):
        return f"{self.branch.code} {self.label}"


class OrderCounter(models.Model):
    """Last order number handed out for a branch on a business day."""

    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="+")
    business_date = models.DateField()
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["branch", "business_date"], name="uniq_counter_per_day"),
        ]


class Order(BaseModel):
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="orders")
    table = models.ForeignKey(
        Table, null=True, blank=True, on_delete=models.PROTECT, related_name="orders"
    )
    channel = models.CharField(max_length=10, choices=Channel.choices)
    status = models.CharField(
        max_length=20, choices=OrderStatus.choices, default=OrderStatus.DRAFT
    )
    number = models.PositiveIntegerField()  # the "#42" printed on kitchen tickets
    business_date = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    waiter = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    notes = models.CharField(max_length=255, blank=True)
    client_ref = models.UUIDField(null=True, blank=True)
    # Tax rules are copied onto the order so later changes never alter old orders.
    tax_rate = models.DecimalField(max_digits=5, decimal_places=4)
    prices_include_tax = models.BooleanField()
    subtotal = MoneyField(default=0)
    tax = MoneyField(default=0)
    total = MoneyField(default=0)
    payment_status = models.CharField(
        max_length=10, choices=PaymentStatus.choices, default=PaymentStatus.UNPAID
    )
    # a cache of the payments ledger, changed only by payments.services
    amount_paid = MoneyField(default=0)
    amount_refunded = MoneyField(default=0)
    sent_at = models.DateTimeField(null=True, blank=True)
    cancelled_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["branch", "status"],
                         name="order_branch_status"),
            models.Index(fields=["branch", "business_date"],
                         name="order_branch_day"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["branch", "business_date", "number"], name="uniq_order_number_per_day"
            ),
            # NULLs never collide in a unique constraint, so orders without a
            # client_ref are unaffected and only repeated refs are blocked.
            models.UniqueConstraint(
                fields=["branch", "client_ref"], name="uniq_order_client_ref"),
            models.CheckConstraint(
                condition=Q(subtotal__gte=0, tax__gte=0, total__gte=0),
                name="order_amounts_non_negative",

            ),
            models.CheckConstraint(condition=Q(
                amount_paid__gte=0), name="order_paid_non_negative"),
            models.CheckConstraint(
                condition=Q(amount_refunded__gte=0), name="order_refunded_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(amount_refunded__lte=F("amount_paid")), name="order_refund_within_paid"
            ),
        ]

    def __str__(self):
        return f"#{self.number} ({self.branch.code})"

    @property
    def net_paid(self):
        return self.amount_paid - self.amount_refunded

    @property
    def refund_due(self):
        """What the business owes back: all of it for a cancelled order, else any overpayment."""
        if self.status == OrderStatus.CANCELLED:
            return self.net_paid
        return max(self.net_paid - self.total, Decimal(0))


class OrderLine(PublicIDModel, TimeStampedModel):
    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, related_name="lines")
    menu_item = models.ForeignKey(
        "catalog.MenuItem", on_delete=models.PROTECT, related_name="order_lines"
    )
    # name at time of sale; items get renamed
    item_name = models.CharField(max_length=200)
    quantity = models.PositiveSmallIntegerField()
    unit_price = MoneyField()  # frozen when the line is added
    notes = models.CharField(max_length=255, blank=True)
    # Set when the order is sent to the kitchen:
    recipe_version = models.PositiveIntegerField(null=True, blank=True)
    # value of the stock that left, for the whole line
    cost_total = UnitCostField(default=0)
    cost_known = models.BooleanField(default=False)
    voided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(
                quantity__gte=1), name="orderline_quantity_positive"),
            models.CheckConstraint(condition=Q(
                unit_price__gte=0), name="orderline_price_non_negative"),
            models.CheckConstraint(condition=Q(
                cost_total__gte=0), name="orderline_cost_non_negative"),
        ]

    @property
    def is_voided(self):
        return self.voided_at is not None


class OrderEvent(AppendOnlyModel):
    """Append-only history: who did what to an order, and when."""

    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, related_name="events")
    event_type = models.CharField(max_length=30)
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20, blank=True)
    message = models.CharField(max_length=255, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(
            fields=["order", "created_at"], name="orderevent_order_time")]


class OrderStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    AWAITING_PAYMENT = "awaiting_payment", "Awaiting payment"
    IN_KITCHEN = "in_kitchen", "In kitchen"
    READY = "ready", "Ready"
    SERVED = "served", "Served"
    CANCELLED = "cancelled", "Cancelled"


class PaymentStatus(models.TextChoices):
    UNPAID = "unpaid", "Unpaid"
    PARTIAL = "partial", "Partially paid"
    PAID = "paid", "Paid"
    REFUNDED = "refunded", "Refunded"


class VoidStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"


class VoidDisposition(models.TextChoices):
    NOT_MADE = "not_made", "Not made yet"
    MADE = "made", "Already made"


class VoidRequest(BaseModel):
    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, related_name="void_requests")
    line = models.ForeignKey(
        OrderLine, on_delete=models.PROTECT, related_name="void_requests")
    reason = models.CharField(max_length=255)
    status = models.CharField(
        max_length=10, choices=VoidStatus.choices, default=VoidStatus.PENDING)
    disposition = models.CharField(
        max_length=10, choices=VoidDisposition.choices, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [
            # One open question per item at a time.
            models.UniqueConstraint(
                fields=["line"], condition=Q(status="pending"), name="one_pending_void_per_line"
            ),
            models.CheckConstraint(
                condition=(
                    Q(status="pending", decided_by__isnull=True,
                      decided_at__isnull=True)
                    | (~Q(status="pending") & Q(decided_by__isnull=False, decided_at__isnull=False))
                ),
                name="void_decision_is_complete",
            ),
            models.CheckConstraint(
                condition=~Q(status="approved") | ~Q(disposition=""),
                name="approved_void_has_disposition",
            ),
            models.CheckConstraint(condition=~Q(
                reason=""), name="void_has_reason"),
        ]
