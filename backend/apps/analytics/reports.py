from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db.models import (
    Case, Count, DecimalField, ExpressionWrapper, F, IntegerField, Q, Sum, Value, When,
)

from apps.catalog.models import MenuItem
from apps.core.money import quantize_cost, quantize_money
from apps.orders.models import Order, OrderLine, OrderStatus
from apps.payments.models import Payment, Refund

ZERO = Decimal(0)
ONE = Decimal(1)
RATIO = Decimal("0.0001")  # 0.4600 means 46%

# An order is a sale once it has reached the kitchen and until it is cancelled.
SALE_STATUSES = (OrderStatus.IN_KITCHEN, OrderStatus.READY, OrderStatus.SERVED)

# a business choice: set branch.settings["target_food_cost_pct"]
DEFAULT_TARGET_FOOD_COST = Decimal("0.35")
POPULARITY_FACTOR = Decimal("0.7")
MIN_ITEMS_TO_CLASSIFY = 4

SALES_COST_KEYS = ("cogs", "gross_margin", "food_cost_pct",
                   "cost_incomplete_lines")
ITEM_COST_KEYS = (
    "unit_cost", "cost", "margin", "unit_margin", "food_cost_pct",
    "cost_complete", "classification", "loss_making", "above_target",
)
ITEM_TOTAL_COST_KEYS = ("cost", "margin", "food_cost_pct", "cost_complete")


def _line_value():
    return ExpressionWrapper(
        F("unit_price") * F("quantity"),
        output_field=DecimalField(max_digits=34, decimal_places=9),
    )


def _ratio(numerator, denominator):
    if denominator is None or denominator <= 0:
        return None
    return (numerator / denominator).quantize(RATIO, ROUND_HALF_UP)


def target_food_cost(branch):
    raw = (branch.settings or {}).get("target_food_cost_pct")
    if raw is None:
        return DEFAULT_TARGET_FOOD_COST
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return DEFAULT_TARGET_FOOD_COST
    return value if value.is_finite() and 0 < value < 1 else DEFAULT_TARGET_FOOD_COST


# ---------- daily sales ----------

def sales_summary(branch, start_date, end_date):
    in_range = Order.objects.filter(
        branch=branch, business_date__gte=start_date, business_date__lte=end_date
    )
    sold = in_range.filter(status__in=SALE_STATUSES)

    # Aliases are prefixed (n_orders, sum_tax...) because an annotation may not
    # share a name with a model field, and Order already has "tax" and "total".
    sales = {
        row["business_date"]: row
        for row in sold.values("business_date").annotate(
            n_orders=Count("id"), sum_total=Sum("total"), sum_tax=Sum("tax"), sum_net=Sum("subtotal"),
        )
    }
    cancelled = {
        row["business_date"]: row["n"]
        for row in in_range.filter(status=OrderStatus.CANCELLED)
        .values("business_date").annotate(n=Count("id"))
    }
    channels = {
        row["channel"]: {"orders": row["n"],
                         "net_sales": quantize_money(row["net"])}
        for row in sold.values("channel").annotate(n=Count("id"), net=Sum("subtotal"))
    }

    sold_lines = OrderLine.objects.filter(order__in=sold)
    costs = {
        row["order__business_date"]: row
        for row in sold_lines.filter(voided_at__isnull=True)
        .values("order__business_date")
        .annotate(cogs=Sum("cost_total"), unknown=Count("id", filter=Q(cost_known=False)))
    }
    voids = {
        row["order__business_date"]: row
        for row in sold_lines.filter(voided_at__isnull=False)
        .values("order__business_date")
        .annotate(units=Sum("quantity"), value=Sum(_line_value()))
    }

    received = {
        (row["business_date"], row["method"]): row["amount_sum"]
        for row in Payment.objects.filter(
            branch=branch, business_date__gte=start_date, business_date__lte=end_date
        ).values("business_date", "method").annotate(amount_sum=Sum("amount"))
    }
    refunded = {
        (row["business_date"], row["method"]): row["amount_sum"]
        for row in Refund.objects.filter(
            branch=branch, business_date__gte=start_date, business_date__lte=end_date
        ).values("business_date", "method").annotate(amount_sum=Sum("amount"))
    }
    takings = []
    for key in sorted(set(received) | set(refunded)):
        got, back = received.get(key, ZERO), refunded.get(key, ZERO)
        takings.append(
            {
                "date": key[0], "method": key[1], "received": quantize_money(got),
                "refunded": quantize_money(back), "net": quantize_money(got - back),
            }
        )

    days = []
    total = {
        "orders": 0, "gross": ZERO, "tax": ZERO, "net": ZERO, "cancelled": 0,
        "void_units": 0, "void_value": ZERO, "cogs": ZERO, "unknown": 0,
    }
    current = start_date
    while current <= end_date:  # every day appears, even a day with no sales
        s, c, v = sales.get(current), costs.get(current), voids.get(current)
        n = s["n_orders"] if s else 0
        gross = s["sum_total"] if s else ZERO
        tax = s["sum_tax"] if s else ZERO
        net = s["sum_net"] if s else ZERO
        cogs = c["cogs"] if c else ZERO
        unknown = c["unknown"] if c else 0
        void_units = v["units"] if v else 0
        void_value = v["value"] if v else ZERO
        cancelled_count = cancelled.get(current, 0)
        days.append(
            {
                "date": current, "orders": n, "gross_sales": quantize_money(gross),
                "tax": quantize_money(tax), "net_sales": quantize_money(net),
                "average_check": quantize_money(gross / n) if n else None,
                "cancelled_orders": cancelled_count, "voided_items": void_units,
                "voided_value": quantize_money(void_value),
                "cogs": quantize_money(cogs), "gross_margin": quantize_money(net - cogs),
                "food_cost_pct": _ratio(cogs, net), "cost_incomplete_lines": unknown,
            }
        )
        total["orders"] += n
        total["gross"] += gross
        total["tax"] += tax
        total["net"] += net
        total["cancelled"] += cancelled_count
        total["void_units"] += void_units
        total["void_value"] += void_value
        total["cogs"] += cogs
        total["unknown"] += unknown
        current += timedelta(days=1)

    totals = {
        "orders": total["orders"], "gross_sales": quantize_money(total["gross"]),
        "tax": quantize_money(total["tax"]), "net_sales": quantize_money(total["net"]),
        "average_check": quantize_money(total["gross"] / total["orders"]) if total["orders"] else None,
        "cancelled_orders": total["cancelled"], "voided_items": total["void_units"],
        "voided_value": quantize_money(total["void_value"]),
        "cogs": quantize_money(total["cogs"]),
        "gross_margin": quantize_money(total["net"] - total["cogs"]),
        "food_cost_pct": _ratio(total["cogs"], total["net"]),
        "cost_incomplete_lines": total["unknown"],
    }
    return {"days": days, "totals": totals, "by_channel": channels, "takings": takings}


# ---------- items ----------

def _classify(rows):
    """Menu engineering over rows that have a known cost. Returns (labels, thresholds)."""
    if len(rows) < MIN_ITEMS_TO_CLASSIFY:
        return {}, {
            "classified_items": len(rows), "popularity_share_threshold": None,
            "average_unit_margin": None,
        }
    total_units = sum(row["units"] for row in rows)
    popularity_threshold = POPULARITY_FACTOR / len(rows)
    average_margin = sum(row["unit_margin"] * row["units"]
                         for row in rows) / total_units
    labels = {}
    for row in rows:
        popular = Decimal(row["units"]) / total_units >= popularity_threshold
        profitable = row["unit_margin"] >= average_margin
        if popular:
            labels[row["item"].pk] = "star" if profitable else "plowhorse"
        else:
            labels[row["item"].pk] = "puzzle" if profitable else "dog"
    return labels, {
        "classified_items": len(rows),
        "popularity_share_threshold": popularity_threshold.quantize(RATIO, ROUND_HALF_UP),
        "average_unit_margin": quantize_money(average_margin),
    }


def item_performance(branch, start_date, end_date):
    lines = OrderLine.objects.filter(
        order__branch=branch, order__business_date__gte=start_date,
        order__business_date__lte=end_date, order__status__in=SALE_STATUSES,
        voided_at__isnull=True,
    )
    # Grouped by the tax settings frozen on each order, so net revenue uses the
    # right rule even if tax settings changed during the period.
    groups = lines.values("menu_item_id", "order__prices_include_tax", "order__tax_rate").annotate(
        units=Sum("quantity"), gross=Sum(_line_value()), cost=Sum("cost_total"),
        unknown_units=Sum(
            Case(When(cost_known=False, then=F("quantity")),
                 default=Value(0), output_field=IntegerField())
        ),
    )
    by_item = {}
    for group in groups:
        data = by_item.setdefault(
            group["menu_item_id"], {"units": 0,
                                    "net": ZERO, "cost": ZERO, "unknown": 0}
        )
        gross = group["gross"]
        data["net"] += (
            gross / (ONE + group["order__tax_rate"]
                     ) if group["order__prices_include_tax"] else gross
        )
        data["units"] += group["units"]
        data["cost"] += group["cost"]
        data["unknown"] += group["unknown_units"]

    items = {
        item.pk: item
        for item in MenuItem.objects.filter(pk__in=by_item).select_related("category")
    }
    internal = [
        {
            "item": items[item_id], "units": data["units"], "net": data["net"],
            "cost": data["cost"], "complete": data["unknown"] == 0,
            "unit_margin": (data["net"] - data["cost"]) / data["units"],
        }
        for item_id, data in by_item.items()
    ]

    labels, thresholds = _classify(
        [row for row in internal if row["complete"]])
    target = target_food_cost(branch)
    total_units = sum(row["units"] for row in internal)
    total_net = sum((row["net"] for row in internal), ZERO)
    total_cost = sum((row["cost"] for row in internal), ZERO)

    rows = []
    for row in internal:
        item, units, net, cost = row["item"], row["units"], row["net"], row["cost"]
        rows.append(
            {
                "menu_item": item.public_id, "name": item.name, "category": item.category.name,
                "units": units, "units_share": _ratio(Decimal(units), Decimal(total_units)),
                "net_revenue": quantize_money(net), "revenue_share": _ratio(net, total_net),
                "unit_net_price": quantize_money(net / units),
                "unit_cost": quantize_cost(cost / units), "cost": quantize_money(cost),
                "margin": quantize_money(net - cost), "unit_margin": quantize_money(row["unit_margin"]),
                "food_cost_pct": _ratio(cost, net), "cost_complete": row["complete"],
                "classification": labels.get(item.pk),
                "loss_making": row["complete"] and row["unit_margin"] < 0,
                "above_target": row["complete"] and net > 0 and cost / net > target,
            }
        )
    rows.sort(key=lambda r: (-r["net_revenue"], r["name"]))
    return {
        "items": rows,
        "totals": {
            "units": total_units, "net_revenue": quantize_money(total_net),
            "cost": quantize_money(total_cost), "margin": quantize_money(total_net - total_cost),
            "food_cost_pct": _ratio(total_cost, total_net),
            "cost_complete": all(row["complete"] for row in internal),
        },
        "menu_engineering": thresholds,
        "target_food_cost_pct": target,
    }
