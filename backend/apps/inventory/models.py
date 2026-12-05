from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from apps.core.models import AppendOnlyModel, BaseModel, PublicIDModel, TimeStampedModel
from apps.core.money import QuantityField, UnitCostField


class Unit(models.TextChoices):
    GRAM = "g", "Gram"
    MILLILITER = "ml", "Milliliter"
    PIECE = "pcs", "Piece"


class MovementType(models.TextChoices):
    PURCHASE_RECEIPT = "purchase_receipt", "Purchase receipt"
    TRANSFER_IN = "transfer_in", "Transfer in"
    SALE_REVERSAL = "sale_reversal", "Sale reversal"
    SALE_CONSUMPTION = "sale_consumption", "Sale consumption"
    WASTE = "waste", "Waste"
    TRANSFER_OUT = "transfer_out", "Transfer out"
    RETURN_TO_SUPPLIER = "return_to_supplier", "Return to supplier"
    ADJUSTMENT = "adjustment", "Adjustment"
    COUNT_CORRECTION = "count_correction", "Count correction"


INCOMING_TYPES = {
    MovementType.PURCHASE_RECEIPT, MovementType.TRANSFER_IN, MovementType.SALE_REVERSAL,
}
OUTGOING_TYPES = {
    MovementType.SALE_CONSUMPTION, MovementType.WASTE,
    MovementType.TRANSFER_OUT, MovementType.RETURN_TO_SUPPLIER,
}
# ADJUSTMENT and COUNT_CORRECTION may go either way.


class Ingredient(BaseModel):
    organization = models.ForeignKey(
        "tenancy.Organization", on_delete=models.PROTECT, related_name="ingredients"
    )
    name = models.CharField(max_length=200)
    category = models.CharField(max_length=100, blank=True)
    base_unit = models.CharField(max_length=3, choices=Unit.choices)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"), "organization", name="uniq_ingredient_name_per_org"
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.base_unit})"


class BranchStock(TimeStampedModel):
    """Current level per branch and ingredient. Changed ONLY by services.py."""

    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="stock_levels"
    )
    ingredient = models.ForeignKey(
        Ingredient, on_delete=models.PROTECT, related_name="branch_stock"
    )
    # may go negative, see design rules
    quantity = QuantityField(default=0)
    # weighted-average cost per base unit
    avg_cost = UnitCostField(default=0)
    reorder_level = QuantityField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["branch", "ingredient"], name="uniq_stock_row_per_branch_ingredient"
            ),
        ]

    def __str__(self):
        return f"{self.ingredient.name} @ {self.branch.code}: {self.quantity}"


class StockMovement(PublicIDModel, AppendOnlyModel):
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="stock_movements"
    )
    ingredient = models.ForeignKey(
        Ingredient, on_delete=models.PROTECT, related_name="movements"
    )
    movement_type = models.CharField(
        max_length=30, choices=MovementType.choices)
    quantity_delta = QuantityField()           # signed: + adds stock, - removes it
    # cost per base unit applied to this movement
    unit_cost = UnitCostField()
    # running balance, written under a row lock
    balance_after = QuantityField()
    avg_cost_after = UnitCostField()
    reason = models.CharField(max_length=255, blank=True)
    # e.g. "order", "goods_receipt"
    reference_type = models.CharField(max_length=50, blank=True)
    reference_id = models.CharField(max_length=64, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["branch", "ingredient",
                         "created_at"], name="mv_branch_ing_time"),
            models.Index(fields=["branch", "created_at"],
                         name="mv_branch_time"),
            models.Index(fields=["reference_type",
                         "reference_id"], name="mv_reference"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(
                        movement_type__in=sorted(
                            t.value for t in INCOMING_TYPES),
                        quantity_delta__gt=0,
                    )
                    | Q(
                        movement_type__in=sorted(
                            t.value for t in OUTGOING_TYPES),
                        quantity_delta__lt=0,
                    )
                    | (
                        Q(movement_type__in=[
                            MovementType.ADJUSTMENT.value, MovementType.COUNT_CORRECTION.value,
                        ])
                        & ~Q(quantity_delta=0)
                    )
                ),
                name="movement_sign_matches_type",
            ),
        ]

    def __str__(self):
        return f"{self.movement_type} {self.quantity_delta} {self.ingredient_id}"


class CountStatus(models.TextChoices):
    OPEN = "open", "Open"
    POSTED = "posted", "Posted"
    CANCELLED = "cancelled", "Cancelled"


class StockCount(BaseModel):
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="stock_counts"
    )
    status = models.CharField(
        max_length=10, choices=CountStatus.choices, default=CountStatus.OPEN)
    notes = models.CharField(max_length=255, blank=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            # At most one open count per branch. Two people counting "the same
            # shelf" into two sessions is how counts get posted twice.
            models.UniqueConstraint(
                fields=["branch"], condition=Q(status="open"), name="one_open_count_per_branch"
            ),
        ]


class StockCountLine(TimeStampedModel):
    count = models.ForeignKey(
        StockCount, on_delete=models.PROTECT, related_name="lines")
    ingredient = models.ForeignKey(
        Ingredient, on_delete=models.PROTECT, related_name="count_lines")
    counted_quantity = QuantityField()
    # What the system believed at the moment this line was entered. Hidden from counters.
    expected_quantity = QuantityField()
    counted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    counted_at = models.DateTimeField()
    times_counted = models.PositiveSmallIntegerField(default=1)
    # The correction posted for this line; empty if the count matched exactly.
    movement = models.OneToOneField(
        StockMovement, null=True, blank=True, on_delete=models.PROTECT, related_name="count_line"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["count", "ingredient"], name="uniq_ingredient_per_count"),
            models.CheckConstraint(condition=Q(
                counted_quantity__gte=0), name="count_quantity_non_negative"),
        ]

    @property
    def variance(self):
        return self.counted_quantity - self.expected_quantity
