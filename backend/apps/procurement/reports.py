from datetime import datetime, time, timedelta, timezone as dt_timezone
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import (
    Case, Count, DecimalField, ExpressionWrapper, F, Max, Min, OuterRef, Q, Subquery, Sum, Value, When,
)
from django.db.models.functions import Least

from apps.core.money import quantize_cost, quantize_money

from .models import (
    GoodsReceipt, GoodsReceiptLine, PurchaseOrder, PurchaseOrderLine, PurchaseStatus, Supplier,
    SupplierItem, SupplierPrice,
)

ZERO = Decimal(0)
RATIO = Decimal("0.0001")
ONE_DECIMAL = Decimal("0.1")
WIDE = DecimalField(max_digits=34, decimal_places=9)


def _ratio(numerator, denominator):
    if denominator is None or denominator <= 0:
        return None
    return (Decimal(numerator) / Decimal(denominator)).quantize(RATIO, ROUND_HALF_UP)


def _utc_bounds(start_date, end_date):
    """UTC [start, end) covering whole UTC days. Supplier prices belong to the
    organization, not to one branch, so there is no branch clock to use."""
    start = datetime.combine(start_date, time.min, tzinfo=dt_timezone.utc)
    end = datetime.combine(end_date + timedelta(days=1),
                           time.min, tzinfo=dt_timezone.utc)
    return start, end


# ---------- price drift ----------

def _prices_as_of(organization, moment):
    """The price of every supplier item as of `moment`: the newest row before it."""
    rows = (
        SupplierPrice.objects.filter(
            supplier_item__supplier__organization=organization, created_at__lt=moment
        )
        .order_by("supplier_item_id", "-id")
        # PostgreSQL DISTINCT ON: one row per item
        .distinct("supplier_item_id")
        .values_list("supplier_item_id", "price")
    )
    return dict(rows)


def price_drift(organization, start_date, end_date, include_unchanged=False):
    start, end = _utc_bounds(start_date, end_date)
    opening = _prices_as_of(organization, start)
    closing = _prices_as_of(organization, end)
    changes = {
        row["supplier_item_id"]: row
        for row in SupplierPrice.objects.filter(
            supplier_item__supplier__organization=organization, created_at__gte=start, created_at__lt=end
        ).values("supplier_item_id").annotate(n=Count("id"), last=Max("created_at"))
    }
    items = SupplierItem.objects.filter(pk__in=list(
        closing)).select_related("supplier", "ingredient")

    rows, summary = [], {"increased": 0,
                         "decreased": 0, "unchanged": 0, "new": 0}
    for item in items:
        before, after = opening.get(item.pk), closing[item.pk]
        if before is None:
            state, amount, pct = "new", None, None
        else:
            amount = after - before
            pct = _ratio(amount, before) if before > 0 and amount != 0 else (
                Decimal("0.0000") if amount == 0 else None)
            state = "up" if amount > 0 else "down" if amount < 0 else "unchanged"
        summary[{"up": "increased", "down": "decreased"}.get(
            state, state)] += 1
        if state == "unchanged" and not include_unchanged:
            continue
        info = changes.get(item.pk)
        rows.append(
            {
                "supplier": item.supplier.public_id, "supplier_name": item.supplier.name,
                "supplier_item": item.public_id, "ingredient_name": item.ingredient.name,
                "pack": f"{item.pack_quantity} {item.pack_unit}",
                "price_at_start": None if before is None else quantize_money(before),
                "price_at_end": quantize_money(after),
                "change_amount": None if amount is None else quantize_money(amount),
                "change_pct": pct, "status": state,
                "price_changes": info["n"] if info else 0,
                "last_changed_at": info["last"] if info else None,
                "cost_per_base_unit_end": quantize_cost(after / item.base_units_per_pack),
            }
        )
    # Biggest movement first; new items (no percentage) last.
    rows.sort(key=lambda r: (r["change_pct"] is None, -
              abs(r["change_pct"] or ZERO), r["ingredient_name"]))
    return {"rows": rows, "summary": summary}


# ---------- cheapest supplier per ingredient ----------

def best_prices(organization, ingredient_public_id=None):
    latest = Subquery(
        SupplierPrice.objects.filter(supplier_item=OuterRef(
            "pk")).order_by("-id").values("price")[:1]
    )
    items = (
        SupplierItem.objects.filter(
            supplier__organization=organization, is_active=True, supplier__is_active=True,
            ingredient__is_active=True,
        )
        .select_related("supplier", "ingredient")
        .annotate(latest_price=latest)
    )
    if ingredient_public_id:
        items = items.filter(ingredient__public_id=ingredient_public_id)

    grouped = {}
    for item in items:
        if item.latest_price is None:
            continue
        per_unit = item.latest_price / item.base_units_per_pack  # compare per gram/ml/piece
        entry = grouped.setdefault(
            item.ingredient_id, {"ingredient": item.ingredient, "offers": []})
        entry["offers"].append(
            {
                "supplier": item.supplier.public_id, "supplier_name": item.supplier.name,
                "supplier_item": item.public_id, "pack": f"{item.pack_quantity} {item.pack_unit}",
                "price": quantize_money(item.latest_price),
                "cost_per_base_unit": quantize_cost(per_unit), "_raw": per_unit,
            }
        )

    rows = []
    for entry in grouped.values():
        offers = sorted(entry["offers"], key=lambda o: (
            o["_raw"], o["supplier_name"]))
        cheapest = offers[0]["_raw"]
        for offer in offers:
            offer["premium_pct"] = _ratio(
                offer["_raw"] - cheapest, cheapest) if cheapest > 0 else None
            del offer["_raw"]
        ingredient = entry["ingredient"]
        rows.append(
            {
                "ingredient": ingredient.public_id, "ingredient_name": ingredient.name,
                "base_unit": ingredient.base_unit, "comparable": len(offers) > 1, "offers": offers,
            }
        )
    rows.sort(key=lambda r: r["ingredient_name"].lower())
    return {"rows": rows}


# ---------- supplier scorecards ----------

def supplier_scorecards(organization, branches, start_date, end_date):
    """Deliveries, spend and price accuracy are judged by the receipt's business date;
    fill rate and lead time by the date the order was placed, and only once an order
    is finished (a delivery that is merely still on its way is not a failure)."""
    start, end = _utc_bounds(start_date, end_date)

    receipts = GoodsReceipt.objects.filter(
        branch__in=branches, supplier__organization=organization,
        business_date__gte=start_date, business_date__lte=end_date,
    )
    deliveries = {
        row["supplier_id"]: row["n"] for row in receipts.values("supplier_id").annotate(n=Count("id"))
    }
    lines = GoodsReceiptLine.objects.filter(receipt__in=receipts)
    spend = {
        row["receipt__supplier_id"]: row["total"]
        for row in lines.values("receipt__supplier_id").annotate(
            total=Sum(ExpressionWrapper(
                F("packs") * F("unit_price"), output_field=WIDE))
        )
    }
    overcharge = Case(
        When(
            unit_price__gt=F("ordered_unit_price"),
            then=ExpressionWrapper(
                (F("unit_price") - F("ordered_unit_price")) * F("packs"), output_field=WIDE),
        ),
        default=Value(ZERO, output_field=WIDE),
        output_field=WIDE,
    )
    accuracy = {
        row["receipt__supplier_id"]: row
        for row in lines.filter(ordered_unit_price__isnull=False)
        .values("receipt__supplier_id")
        .annotate(
            checked=Count("id"),
            above=Count("id", filter=Q(
                unit_price__gt=F("ordered_unit_price"))),
            over=Sum(overcharge),
        )
    }

    finished = (PurchaseStatus.RECEIVED, PurchaseStatus.CLOSED)
    fill = {
        row["purchase_order__supplier_id"]: row
        for row in PurchaseOrderLine.objects.filter(
            purchase_order__branch__in=branches, purchase_order__supplier__organization=organization,
            purchase_order__status__in=finished,
            purchase_order__ordered_at__gte=start, purchase_order__ordered_at__lt=end,
        )
        .values("purchase_order__supplier_id")
        .annotate(ordered=Sum("packs_ordered"), filled=Sum(Least("packs_received", "packs_ordered")))
    }

    timed = (
        PurchaseOrder.objects.filter(
            branch__in=branches, supplier__organization=organization,
            status__in=(PurchaseStatus.PARTIAL, *finished),
            ordered_at__gte=start, ordered_at__lt=end,
        )
        .annotate(first_receipt=Min("receipts__created_at"), first_day=Min("receipts__business_date"))
        .filter(first_receipt__isnull=False)
        .values("supplier_id", "ordered_at", "expected_at", "first_receipt", "first_day")
    )
    lead = {}
    for row in timed:
        data = lead.setdefault(row["supplier_id"], {
                               "hours": ZERO, "n": 0, "due": 0, "on_time": 0})
        data["hours"] += Decimal(str((row["first_receipt"] -
                                 row["ordered_at"]).total_seconds())) / Decimal(3600)
        data["n"] += 1
        if row["expected_at"] is not None:
            data["due"] += 1
            data["on_time"] += 1 if row["first_day"] <= row["expected_at"] else 0

    supplier_ids = set(deliveries) | set(fill) | set(lead)
    suppliers = {s.pk: s for s in Supplier.objects.filter(pk__in=supplier_ids)}
    rows = []
    for supplier_id in supplier_ids:
        acc, filled, timing = accuracy.get(supplier_id), fill.get(
            supplier_id), lead.get(supplier_id)
        checked = acc["checked"] if acc else 0
        above = acc["above"] if acc else 0
        rows.append(
            {
                "supplier": suppliers[supplier_id].public_id,
                "supplier_name": suppliers[supplier_id].name,
                "deliveries": deliveries.get(supplier_id, 0),
                "spend": quantize_money(spend.get(supplier_id, ZERO)),
                "price_lines_checked": checked,
                "price_lines_above_quote": above,
                "overcharge_total": quantize_money((acc["over"] if acc else ZERO) or ZERO),
                "price_accuracy": _ratio(checked - above, checked),
                "ordered_packs": filled["ordered"] if filled else ZERO,
                "filled_packs": filled["filled"] if filled else ZERO,
                "fill_rate": _ratio(filled["filled"], filled["ordered"]) if filled else None,
                "orders_timed": timing["n"] if timing else 0,
                "avg_lead_time_hours": (
                    (timing["hours"] / timing["n"]).quantize(ONE_DECIMAL,
                                                             ROUND_HALF_UP) if timing else None
                ),
                "on_time_rate": _ratio(timing["on_time"], timing["due"]) if timing else None,
            }
        )
    rows.sort(key=lambda r: (-r["spend"], r["supplier_name"]))
    return {"rows": rows}
