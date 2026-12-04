from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import AppendOnlyModel, PublicIDModel
from apps.core.money import QuantityField


class Recipe(PublicIDModel, AppendOnlyModel):
    """One immutable version of how a menu item is made. Current = highest version."""

    menu_item = models.ForeignKey(
        "catalog.MenuItem", on_delete=models.PROTECT, related_name="recipes"
    )
    version = models.PositiveIntegerField()
    yield_portions = models.DecimalField(
        max_digits=8, decimal_places=3, default=1)
    notes = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["menu_item", "version"], name="uniq_recipe_version"),
            models.CheckConstraint(
                condition=Q(yield_portions__gt=0), name="recipe_yield_positive"
            ),
        ]

    def __str__(self):
        return f"{self.menu_item} v{self.version}"


class RecipeLine(AppendOnlyModel):
    recipe = models.ForeignKey(
        Recipe, on_delete=models.PROTECT, related_name="lines")
    ingredient = models.ForeignKey(
        "inventory.Ingredient", on_delete=models.PROTECT, related_name="recipe_lines"
    )
    quantity = QuantityField()  # in the ingredient's BASE unit, for the whole batch
    waste_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["recipe", "ingredient"], name="uniq_ingredient_per_recipe"
            ),
            models.CheckConstraint(condition=Q(
                quantity__gt=0), name="recipeline_quantity_positive"),
            models.CheckConstraint(
                condition=Q(waste_pct__gte=0, waste_pct__lt=100), name="recipeline_waste_range"
            ),
        ]
