from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.audit.models import AuditEntry
from apps.inventory.models import Ingredient
from apps.procurement import services
from apps.procurement.models import PurchaseOrder, Supplier
from apps.tenancy.business_day import business_date
from apps.tenancy.models import Organization


def drafted(main, supplier, keeper, *entries):
    return services.create_purchase_order(
        branch=main, supplier=supplier, actor=keeper,
        lines=[{"supplier_item": item, "packs": packs}
               for item, packs in entries],
    )


@pytest.mark.django_db
def test_a_draft_freezes_the_quoted_price(main, supplier, sack, eggs, keeper, owner):
    order = services.create_purchase_order(
        branch=main, supplier=supplier, actor=keeper, notes="Weekly",
        lines=[{"supplier_item": sack, "packs": 2}, {
            "supplier_item": eggs, "packs": "4.5"}],
    )
    assert order.status == "draft" and order.reference == f"PO-{order.pk:06d}" and order.created_by == keeper
    quoted = {line.supplier_item_id: (
        line.packs_ordered, line.unit_price) for line in order.lines.all()}
    assert quoted[sack.pk] == (Decimal("2"), Decimal("2500.00"))
    assert quoted[eggs.pk] == (Decimal("4.5"), Decimal("450.00"))
    services.set_price(supplier_item=sack, price="3000", actor=owner)
    assert order.lines.get(supplier_item=sack).unit_price == Decimal(
        "2500.00")  # the draft keeps its quote


@pytest.mark.django_db
def test_invalid_purchase_orders_are_rejected(org, main, supplier, sack, menu, keeper, owner):
    other = Supplier.objects.create(organization=org, name="Other Supplier")
    theirs = services.add_supplier_item(
        supplier=other, ingredient=menu.cheese, pack_quantity=1, pack_unit="kg", price="300", actor=owner
    )
    rival = Organization.objects.create(name="Rival", slug="rival")
    rival_supplier = Supplier.objects.create(
        organization=rival, name="Rival Supplier")
    past = business_date(main) - timedelta(days=1)
    one = [{"supplier_item": sack, "packs": 1}]
    base = dict(branch=main, supplier=supplier, actor=keeper, lines=one)
    for bad in (
        {"lines": []},
        {"lines": [{"supplier_item": sack, "packs": 1},
                   {"supplier_item": sack, "packs": 2}]},
        # sold by someone else
        {"lines": [{"supplier_item": theirs, "packs": 1}]},
        {"lines": [{"supplier_item": sack, "packs": 0}]},
        {"lines": [{"supplier_item": sack, "packs": "1.2345"}]},
        {"expected_at": past},
        {"supplier": rival_supplier},
        {"actor": None},
        {"notes": "x" * 256},
    ):
        with pytest.raises(ValidationError):
            services.create_purchase_order(**{**base, **bad})
    sack.is_active = False
    sack.save()
    with pytest.raises(ValidationError):
        services.create_purchase_order(**base)
    assert PurchaseOrder.objects.count() == 0


@pytest.mark.django_db
def test_placing_an_order_refreshes_the_quote_and_only_works_once(main, supplier, sack, keeper, owner):
    order = drafted(main, supplier, keeper, (sack, 2))
    # the price moved while it sat as a draft
    services.set_price(supplier_item=sack, price="2700", actor=owner)
    placed = services.place_order(purchase_order=order, actor=keeper)
    assert placed.status == "ordered" and placed.ordered_by == keeper and placed.ordered_at is not None
    assert order.lines.get().unit_price == Decimal("2700.00")
    assert AuditEntry.objects.get(action="purchase_order.placed").after == {
        "repriced_lines": 1}
    with pytest.raises(ValidationError):
        services.place_order(purchase_order=order, actor=keeper)


@pytest.mark.django_db
def test_cancelling_and_closing_follow_the_lifecycle(main, supplier, sack, keeper):
    draft = drafted(main, supplier, keeper, (sack, 1))
    with pytest.raises(ValidationError):
        services.cancel_purchase_order(
            purchase_order=draft, reason="  ", actor=keeper)
    assert services.cancel_purchase_order(
        purchase_order=draft, reason="Not needed", actor=keeper).status == "cancelled"
    with pytest.raises(ValidationError):
        services.place_order(purchase_order=draft, actor=keeper)
    with pytest.raises(ValidationError):
        services.close_purchase_order(
            purchase_order=draft, reason="Nope", actor=keeper)

    open_order = services.place_order(purchase_order=drafted(
        main, supplier, keeper, (sack, 1)), actor=keeper)
    closed = services.close_purchase_order(
        purchase_order=open_order, reason="Supplier is out of stock", actor=keeper)
    assert closed.status == "closed" and closed.closed_reason == "Supplier is out of stock"
