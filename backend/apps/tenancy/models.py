from decimal import Decimal

from django.db import models

from apps.core.models import BaseModel


class Organization(BaseModel):
    name = models.CharField(max_length=200)
    slug = models.SlugField(unique=True)
    currency = models.CharField(max_length=3, default="ETB")
    default_tax_rate = models.DecimalField(
        max_digits=5, decimal_places=4, default=Decimal("0.1500")
    )
    prices_include_tax = models.BooleanField(
        default=True,
        help_text="True if menu prices already include tax (the tax is inside the price).",
    )
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class Branch(BaseModel):
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="branches"
    )
    name = models.CharField(max_length=200)
    code = models.CharField(max_length=20)
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    timezone = models.CharField(max_length=64, default="Africa/Addis_Ababa")
    is_active = models.BooleanField(default=True)
    settings = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["organization", "name"]
        verbose_name_plural = "branches"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "code"], name="uniq_branch_code_per_org"
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.code})"
