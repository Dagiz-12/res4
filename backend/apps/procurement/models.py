from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from apps.core.models import AppendOnlyModel, BaseModel, PublicIDModel, TimeStampedModel
from apps.core.money import MoneyField, QuantityField
from apps.inventory.units import UNITS, factor


class Supplier(BaseModel):
    organization = models.ForeignKey(
        "tenancy.Organization", on_delete=models.PROTECT, related_name="suppliers"
    )
    name = models.CharField(max_length=200)
    contact_name = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    payment_terms = models.CharField(
        max_length=100, blank=True)  # e.g. "Net 14"
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"), "organization", name="uniq_supplier_name_per_org"),
        ]

    def __str__(self):
        return self.name


class SupplierItem(BaseModel):
    """One thing a supplier sells, in one pack size."""

    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, related_name="items")
    ingredient = models.ForeignKey(
        "inventory.Ingredient", on_delete=models.PROTECT, related_name="supplier_items"
    )
    description = models.CharField(
        max_length=200, blank=True)  # their name or code for it
    pack_quantity = QuantityField()
    # Built from a dict, so the order is stable (a set here would make migrations flip).
    pack_unit = models.CharField(max_length=3, choices=[
                                 (unit, unit) for unit in UNITS])
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["supplier", "ingredient", "pack_quantity", "pack_unit"], name="uniq_supplier_pack"
            ),
            models.CheckConstraint(condition=Q(
                pack_quantity__gt=0), name="supplieritem_pack_positive"),
        ]

    @property
    def base_units_per_pack(self):
        return self.pack_quantity * factor(self.pack_unit, self.ingredient.base_unit)

    def __str__(self):
        return f"{self.ingredient.name} ({self.pack_quantity} {self.pack_unit}) from {self.supplier.name}"


class PriceSource(models.TextChoices):
    MANUAL = "manual", "Entered by hand"
    INVOICE = "invoice", "Seen on an invoice"


class SupplierPrice(PublicIDModel, AppendOnlyModel):
    """The price of ONE PACK. The newest row is the current price."""

    supplier_item = models.ForeignKey(
        SupplierItem, on_delete=models.PROTECT, related_name="prices")
    price = MoneyField()
    source = models.CharField(max_length=10, choices=PriceSource.choices)
    note = models.CharField(max_length=255, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(
            fields=["supplier_item", "-id"], name="supplierprice_item_latest")]
        constraints = [models.CheckConstraint(condition=Q(
            price__gte=0), name="supplierprice_non_negative")]


class PurchaseStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    ORDERED = "ordered", "Ordered"
    PARTIAL = "partial", "Partially received"
    RECEIVED = "received", "Received"
    CLOSED = "closed", "Closed short"
    CANCELLED = "cancelled", "Cancelled"


class PurchaseOrder(BaseModel):
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="purchase_orders")
    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, related_name="purchase_orders")
    status = models.CharField(
        max_length=10, choices=PurchaseStatus.choices, default=PurchaseStatus.DRAFT)
    expected_at = models.DateField(null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    ordered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    ordered_at = models.DateTimeField(null=True, blank=True)
    closed_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["branch", "status"], name="po_branch_status"),
            models.Index(fields=["supplier", "-created_at"],
                         name="po_supplier_time"),
        ]

    @property
    def reference(self):
        return f"PO-{self.pk:06d}"

    def __str__(self):
        return self.reference


class PurchaseOrderLine(TimeStampedModel):
    purchase_order = models.ForeignKey(
        PurchaseOrder, on_delete=models.PROTECT, related_name="lines")
    supplier_item = models.ForeignKey(
        SupplierItem, on_delete=models.PROTECT, related_name="order_lines")
    packs_ordered = QuantityField()
    unit_price = MoneyField()  # per pack, frozen when ordered
    # a cache, changed only by receive_goods
    packs_received = QuantityField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["purchase_order", "supplier_item"], name="uniq_item_per_purchase_order"
            ),
            models.CheckConstraint(condition=Q(
                packs_ordered__gt=0), name="poline_packs_positive"),
            models.CheckConstraint(condition=Q(
                packs_received__gte=0), name="poline_received_non_negative"),
            models.CheckConstraint(condition=Q(
                unit_price__gte=0), name="poline_price_non_negative"),
        ]


class GoodsReceipt(PublicIDModel, AppendOnlyModel):
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="goods_receipts")
    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, related_name="goods_receipts")
    purchase_order = models.ForeignKey(
        PurchaseOrder, null=True, blank=True, on_delete=models.PROTECT, related_name="receipts"
    )
    invoice_number = models.CharField(max_length=60, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    business_date = models.DateField()
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    client_ref = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(
            fields=["branch", "business_date"], name="receipt_branch_day")]
        constraints = [
            # Blank invoice numbers are exempt (a market purchase has none).
            models.UniqueConstraint(
                fields=["supplier", "invoice_number"], condition=~Q(invoice_number=""),
                name="uniq_invoice_per_supplier",
            ),
            models.UniqueConstraint(
                fields=["branch", "client_ref"], name="uniq_receipt_client_ref"),
        ]


class GoodsReceiptLine(AppendOnlyModel):
    receipt = models.ForeignKey(
        GoodsReceipt, on_delete=models.PROTECT, related_name="lines")
    supplier_item = models.ForeignKey(
        SupplierItem, on_delete=models.PROTECT, related_name="receipt_lines")
    po_line = models.ForeignKey(
        PurchaseOrderLine, null=True, blank=True, on_delete=models.PROTECT, related_name="receipt_lines"
    )
    packs = QuantityField()
    # what the invoice charged, per pack
    unit_price = MoneyField()
    # what the PO quoted, if there was a PO
    ordered_unit_price = MoneyField(null=True, blank=True)
    movement = models.OneToOneField(
        "inventory.StockMovement", on_delete=models.PROTECT, related_name="receipt_line"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["receipt", "supplier_item"], name="uniq_item_per_receipt"),
            models.CheckConstraint(condition=Q(
                packs__gt=0), name="receiptline_packs_positive"),
            models.CheckConstraint(condition=Q(
                unit_price__gte=0), name="receiptline_price_non_negative"),
        ]
