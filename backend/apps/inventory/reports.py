from decimal import Decimal

from django.db.models import DecimalField, ExpressionWrapper, F, Sum

from apps.core.money import quantize_money, quantize_qty
from apps.tenancy.business_day import business_day_bounds

from .models import CountStatus, Ingredient, MovementType, StockCountLine, StockMovement

ZERO = Decimal(0)
RATIO = Decimal("0.0001")  # 0.5000 means 50%
M = MovementType

COST_ROW_KEYS = ("theoretical_usage_value",
                 "waste_value", "unexplained_loss_value")
COST_TOTAL_KEYS = COST_ROW_KEYS + ("unexplained_pct_of_usage_value",)


def _balances(branch, before):
    """Stock level per ingredient as of `before`: the latest ledger balance_after."""
    rows = (
        StockMovement.objects.filter(branch=branch, created_at__lt=before)
        .order_by("ingredient_id", "-id")
        # PostgreSQL DISTINCT ON: the newest row per ingredient
        .distinct("ingredient_id")
        .values_list("ingredient_id", "balance_after")
    )
    return dict(rows)


def variance_report(branch, start_date, end_date):
    start, end = business_day_bounds(branch, start_date, end_date)

    value = ExpressionWrapper(
        F("quantity_delta") * F("unit_cost"),
        output_field=DecimalField(max_digits=34, decimal_places=9),
    )
    sums = {}  # (ingredient_id, movement_type) -> (quantity, value)
    grouped = (
        StockMovement.objects.filter(
            branch=branch, created_at__gte=start, created_at__lt=end)
        .values("ingredient_id", "movement_type")
        .annotate(qty=Sum("quantity_delta"), val=Sum(value))
    )
    for row in grouped:
        sums[(row["ingredient_id"], row["movement_type"])] = (
            row["qty"], row["val"])

    opening = _balances(branch, start)
    closing = _balances(branch, end)
    counted = set(
        StockCountLine.objects.filter(
            count__branch=branch, count__status=CountStatus.POSTED,
            counted_at__gte=start, counted_at__lt=end,
        ).values_list("ingredient_id", flat=True)
    )
    ids = (
        {ingredient_id for ingredient_id, _ in sums}
        | {i for i, balance in opening.items() if balance}
        | {i for i, balance in closing.items() if balance}
        | counted
    )
    names = {i.pk: i for i in Ingredient.objects.filter(pk__in=ids)}

    def qty(ingredient_id, *types):
        return sum((sums.get((ingredient_id, t.value), (ZERO, ZERO))[0] for t in types), ZERO)

    def val(ingredient_id, *types):
        return sum((sums.get((ingredient_id, t.value), (ZERO, ZERO))[1] for t in types), ZERO)

    rows = []
    total_usage = total_waste = total_unexplained = ZERO
    for ingredient_id in sorted(ids, key=lambda i: names[i].name.lower()):
        ingredient = names[ingredient_id]
        theoretical = -qty(ingredient_id, M.SALE_CONSUMPTION, M.SALE_REVERSAL)
        theoretical_value = - \
            val(ingredient_id, M.SALE_CONSUMPTION, M.SALE_REVERSAL)
        waste = -qty(ingredient_id, M.WASTE)
        waste_value = -val(ingredient_id, M.WASTE)
        corrections = qty(ingredient_id, M.COUNT_CORRECTION)
        unexplained = -corrections  # positive means stock went missing
        unexplained_value = -val(ingredient_id, M.COUNT_CORRECTION)
        was_counted = ingredient_id in counted

        total_usage += theoretical_value
        total_waste += waste_value
        total_unexplained += unexplained_value
        rows.append(
            {
                "ingredient": ingredient.public_id,
                "ingredient_name": ingredient.name,
                "base_unit": ingredient.base_unit,
                "opening": quantize_qty(opening.get(ingredient_id, ZERO)),
                "received": quantize_qty(qty(ingredient_id, M.PURCHASE_RECEIPT, M.TRANSFER_IN)),
                "theoretical_usage": quantize_qty(theoretical),
                "waste": quantize_qty(waste),
                "other_outflow": quantize_qty(-qty(ingredient_id, M.TRANSFER_OUT, M.RETURN_TO_SUPPLIER)),
                "adjustments": quantize_qty(qty(ingredient_id, M.ADJUSTMENT)),
                "count_corrections": quantize_qty(corrections),
                "closing": quantize_qty(closing.get(ingredient_id, ZERO)),
                # Without a count in the period we cannot say what, if anything, is missing.
                "counted": was_counted,
                "unexplained_loss": quantize_qty(unexplained),
                "unexplained_pct": (
                    (unexplained / theoretical).quantize(RATIO)
                    if was_counted and theoretical > 0 else None
                ),
                "theoretical_usage_value": quantize_money(theoretical_value),
                "waste_value": quantize_money(waste_value),
                "unexplained_loss_value": quantize_money(unexplained_value),
            }
        )

    totals = {
        "theoretical_usage_value": quantize_money(total_usage),
        "waste_value": quantize_money(total_waste),
        "unexplained_loss_value": quantize_money(total_unexplained),
        "unexplained_pct_of_usage_value": (
            (total_unexplained / total_usage).quantize(RATIO) if total_usage > 0 else None
        ),
    }
    return {"rows": rows, "totals": totals}
