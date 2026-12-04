from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from apps.core.models import BaseModel, TimeStampedModel
from apps.core.money import MoneyField


class Category(BaseModel):
    organization = models.ForeignKey(
        "tenancy.Organization", on_delete=models.PROTECT, related_name="menu_categories"
    )
    name = models.CharField(max_length=100)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name_plural = "categories"
        constraints = [
            models.UniqueConstraint(
                Lower("name"), "organization", name="uniq_category_name_per_org"
            ),
        ]

    def __str__(self):
        return self.name


class MenuItem(BaseModel):
    organization = models.ForeignKey(
        "tenancy.Organization", on_delete=models.PROTECT, related_name="menu_items"
    )
    category = models.ForeignKey(
        Category, on_delete=models.PROTECT, related_name="items")
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    base_price = MoneyField()  # the organization-wide price; branches may override it
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"), "organization", name="uniq_menuitem_name_per_org"
            ),
            models.CheckConstraint(
                condition=Q(base_price__gte=0), name="menuitem_price_non_negative"
            ),
        ]

    def __str__(self):
        return self.name


class BranchMenuItem(TimeStampedModel):
    """Per-branch availability and optional price override."""

    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="menu_entries"
    )
    menu_item = models.ForeignKey(
        MenuItem, on_delete=models.PROTECT, related_name="branch_entries"
    )
    # NULL means "use the base price"
    price = MoneyField(null=True, blank=True)
    is_available = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["branch", "menu_item"], name="uniq_menu_entry_per_branch"
            ),
            models.CheckConstraint(
                condition=Q(price__isnull=True) | Q(price__gte=0),
                name="branchmenuitem_price_non_negative",
            ),
        ]
