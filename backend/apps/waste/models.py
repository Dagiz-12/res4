from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel
from apps.core.money import QuantityField, UnitCostField


class WasteReason(models.TextChoices):
    SPOILAGE = "spoilage", "Spoiled"
    EXPIRED = "expired", "Expired"
    PREP_ERROR = "prep_error", "Preparation error"
    SPILL_DROP = "spill_drop", "Spilled or dropped"
    GUEST_RETURN = "guest_return", "Returned by guest"
    OVERPRODUCTION = "overproduction", "Overproduction"
    STAFF_MEAL = "staff_meal", "Staff meal"
    OTHER = "other", "Other (describe it)"
    VOIDED_DISH = "voided_dish", "Voided dish (already made)"


class WasteRecord(BaseModel):
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="waste_records")
    ingredient = models.ForeignKey(
        "inventory.Ingredient", on_delete=models.PROTECT, related_name="waste_records"
    )
    quantity = QuantityField()  # base units, always positive
    reason = models.CharField(max_length=20, choices=WasteReason.choices)
    note = models.CharField(max_length=255, blank=True)
    # Frozen at the moment of loss; later price changes never rewrite it.
    unit_cost = UnitCostField()
    cost_total = UnitCostField()
    cost_known = models.BooleanField()
    movement = models.OneToOneField(
        "inventory.StockMovement", on_delete=models.PROTECT, related_name="waste_record"
    )
    business_date = models.DateField()
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    needs_review = models.BooleanField(default=False)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=255, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["branch", "business_date"],
                         name="waste_branch_day"),
            # A partial index: only the unreviewed, flagged rows. The manager's
            # "what needs my attention" query stays fast however large the table grows.
            models.Index(
                fields=["branch", "created_at"], name="waste_pending_review",
                condition=Q(needs_review=True, reviewed_at__isnull=True),
            ),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(
                quantity__gt=0), name="waste_quantity_positive"),
            models.CheckConstraint(condition=Q(
                cost_total__gte=0), name="waste_cost_non_negative"),
            models.CheckConstraint(
                condition=(
                    Q(reviewed_at__isnull=True, reviewed_by__isnull=True)
                    | Q(reviewed_at__isnull=False, reviewed_by__isnull=False)
                ),
                name="waste_review_is_complete",
            ),
        ]
