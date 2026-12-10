from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.audit.models import AuditEntry
from apps.core.models import AppendOnlyError
from apps.inventory.models import Ingredient
from apps.procurement import services
from apps.procurement.models import Supplier, SupplierItem
from apps.tenancy.models import Organization


@pytest.mark.django_db
def test_a_pack_converts_to_base_units_and_a_cost_per_unit(sack, eggs):
    assert sack.base_units_per_pack == Decimal("50000")  # 50 kg is 50,000 g
    assert sack.prices.get().price / sack.base_units_per_pack == Decimal("0.05")
    assert eggs.base_units_per_pack == Decimal("30")
    first = sack.prices.get()
    assert (first.price, first.source) == (Decimal("2500.00"), "manual")
    entry = AuditEntry.objects.get(
        action="supplier_item.created", object_id=str(sack.public_id))
    assert entry.after["pack"] == "50.000 kg"


@pytest.mark.django_db
def test_invalid_supplier_items_are_rejected(org, supplier, menu, owner, sack):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Ingredient.objects.create(
        organization=rival, name="Sugar", base_unit="g")
    inactive = Ingredient.objects.create(
        organization=org, name="Old", base_unit="g", is_active=False)
    base = dict(supplier=supplier, ingredient=menu.cheese,
                pack_quantity=1, pack_unit="kg", price="100", actor=owner)
    for bad in (
        # litres are not grams
        {"pack_unit": "l"},
        {"pack_unit": "barrel"},
        {"pack_quantity": 0},
        {"pack_quantity": "1.2345"},
        {"price": "-1"},
        {"price": "10.555"},
        {"ingredient": foreign},
        {"ingredient": inactive},
        {"actor": None},
        # the same pack the supplier already sells
        {"ingredient": menu.flour, "pack_quantity": 50},
        {"description": "x" * 201},
    ):
        with pytest.raises(ValidationError):
            services.add_supplier_item(**{**base, **bad})
    supplier.is_active = False
    supplier.save()
    with pytest.raises(ValidationError):
        services.add_supplier_item(**base)
    assert SupplierItem.objects.count() == 1


@pytest.mark.django_db
def test_prices_form_an_append_only_history(sack, owner):
    first = sack.prices.get()
    second = services.set_price(
        supplier_item=sack, price="2600", actor=owner, note="New season")
    assert sack.prices.count() == 2
    assert services.current_price(sack).price == Decimal("2600.00")
    assert first.price == Decimal("2500.00")  # the old row is untouched
    entry = AuditEntry.objects.get(action="supplier_price.changed")
    assert entry.before == {"price": "2500.00"}
    assert (entry.after["price"], entry.after["change_pct"]) == (
        "2600.00", "0.0400")  # +4%

    second.price = Decimal("1")
    with pytest.raises(AppendOnlyError):
        second.save()


@pytest.mark.django_db
def test_pointless_or_invalid_price_changes_are_refused(sack, owner):
    for bad in ("2500", "-1", "10.555"):
        with pytest.raises(ValidationError):
            services.set_price(supplier_item=sack, price=bad, actor=owner)
    with pytest.raises(ValidationError):
        services.set_price(supplier_item=sack, price="2600", actor=None)
    assert sack.prices.count() == 1


@pytest.mark.django_db
def test_supplier_names_are_unique_ignoring_case(org, supplier):
    from django.db import IntegrityError, transaction

    with pytest.raises(IntegrityError), transaction.atomic():
        Supplier.objects.create(organization=org, name="ABEBE MILLS")
    other = Organization.objects.create(name="Other", slug="other")
    # another organization may reuse it
    Supplier.objects.create(organization=other, name="Abebe Mills")
