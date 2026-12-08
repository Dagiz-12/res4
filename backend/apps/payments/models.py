from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.core.models import AppendOnlyModel, BaseModel, PublicIDModel
from apps.core.money import MoneyField


class PaymentMethod(models.TextChoices):
    CASH = "cash", "Cash"
    CARD = "card", "Card"
    MOBILE_MONEY = "mobile_money", "Mobile money"


class DrawerSession(BaseModel):
    """One cashier's cash drawer, from opening float to counted close."""

    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="drawer_sessions"
    )
    cashier = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    opening_float = MoneyField()
    closed_at = models.DateTimeField(null=True, blank=True)
    counted_cash = MoneyField(null=True, blank=True)
    expected_cash = MoneyField(null=True, blank=True)
    # counted - expected; negative means short
    variance = MoneyField(null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["cashier"], condition=Q(closed_at__isnull=True),
                name="one_open_drawer_per_cashier",
            ),
            models.CheckConstraint(
                condition=Q(opening_float__gte=0), name="drawer_float_non_negative"
            ),
        ]

    @property
    def status(self):
        return "closed" if self.closed_at else "open"


class Payment(PublicIDModel, AppendOnlyModel):
    order = models.ForeignKey(
        "orders.Order", on_delete=models.PROTECT, related_name="payments")
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="payments"
    )  # copied from the order so branch/day reports need no join
    business_date = models.DateField()  # the trading day the money was RECEIVED
    method = models.CharField(max_length=20, choices=PaymentMethod.choices)
    amount = MoneyField()    # the part applied to the bill
    tendered = MoneyField()  # what the customer handed over; the surplus is change
    # card approval code / transfer id
    reference = models.CharField(max_length=64, blank=True)
    drawer = models.ForeignKey(
        DrawerSession, null=True, blank=True, on_delete=models.PROTECT, related_name="payments"
    )
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    client_ref = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["branch", "business_date"],
                         name="payment_branch_day"),
            models.Index(fields=["order"], name="payment_order"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(
                amount__gt=0), name="payment_amount_positive"),
            models.CheckConstraint(
                condition=Q(tendered__gte=F("amount")), name="payment_tendered_covers_amount"
            ),
            # Only cash can include change.
            models.CheckConstraint(
                condition=Q(method="cash") | Q(tendered=F("amount")), name="payment_no_change_unless_cash"
            ),
            # Cash must be in a drawer so it can be reconciled.
            models.CheckConstraint(
                condition=~Q(method="cash") | Q(drawer__isnull=False), name="payment_cash_has_drawer"
            ),
            # Card and mobile money must carry a reference.
            models.CheckConstraint(
                condition=Q(method="cash") | ~Q(reference=""), name="payment_electronic_has_reference"
            ),
            # A reference can be used once per method; blank references are exempt.
            models.UniqueConstraint(
                fields=["method", "reference"], condition=~Q(reference=""),
                name="uniq_payment_reference",
            ),
            models.UniqueConstraint(
                fields=["branch", "client_ref"], name="uniq_payment_client_ref"),
        ]

    def __str__(self):
        return f"{self.method} {self.amount}"


class Refund(PublicIDModel, AppendOnlyModel):
    order = models.ForeignKey(
        "orders.Order", on_delete=models.PROTECT, related_name="refunds")
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="refunds")
    business_date = models.DateField()
    method = models.CharField(max_length=20, choices=PaymentMethod.choices)
    amount = MoneyField()
    reason = models.CharField(max_length=255)
    # the provider's reversal id
    reference = models.CharField(max_length=64, blank=True)
    drawer = models.ForeignKey(
        DrawerSession, null=True, blank=True, on_delete=models.PROTECT, related_name="refunds"
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    client_ref = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(
            fields=["branch", "business_date"], name="refund_branch_day")]
        constraints = [
            models.CheckConstraint(condition=Q(
                amount__gt=0), name="refund_amount_positive"),
            models.CheckConstraint(condition=~Q(
                reason=""), name="refund_has_reason"),
            models.CheckConstraint(
                condition=~Q(method="cash") | Q(drawer__isnull=False), name="refund_cash_has_drawer"
            ),
            models.CheckConstraint(
                condition=Q(method="cash") | ~Q(reference=""), name="refund_electronic_has_reference"
            ),
            models.UniqueConstraint(
                fields=["method", "reference"], condition=~Q(reference=""), name="uniq_refund_reference"
            ),
            models.UniqueConstraint(
                fields=["branch", "client_ref"], name="uniq_refund_client_ref"),
        ]
