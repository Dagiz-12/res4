from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation

from apps.catalog.models import BranchMenuItem, MenuItem
from apps.catalog.pricing import effective_price, net_price
from apps.core.money import quantize_money
from apps.recipes.costing import current_recipe, recipe_cost

from .reports import RATIO, item_performance, target_food_cost

ZERO = Decimal(0)
ONE = Decimal(1)
DEFAULT_STEP = Decimal("1")
DEFAULT_MAX_INCREASE = Decimal("0.15")
STAR_CAP_FACTOR = Decimal("0.5")   # a best seller gets half the usual step
# more than 10 points over target is a high-priority problem
HIGH_GAP = Decimal("0.10")
DRIFT_NOTICE = Decimal("0.05")     # mention cost drift of 5% or more
PRIORITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "none": 4}

ASSUMPTIONS = [
    "Suggestions are advice only; no price changes until someone applies one.",
    "static_impact assumes the same number of units would sell at the new price. "
    "In reality demand usually falls as prices rise.",
]


def _setting(branch, key, default, is_valid):
    raw = (branch.settings or {}).get(key)
    if raw is None:
        return default
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return default
    # NaN and Infinity parse as Decimals but break comparisons, so refuse them.
    if not value.is_finite() or not is_valid(value):
        return default
    return value


def pricing_settings(branch):
    return {
        "target_food_cost_pct": target_food_cost(branch),
        "price_rounding_step": _setting(branch, "price_rounding_step", DEFAULT_STEP, lambda v: v > 0),
        "max_price_increase_pct": _setting(
            branch, "max_price_increase_pct", DEFAULT_MAX_INCREASE, lambda v: 0 < v <= 1
        ),
    }


def ceil_to_step(value, step):
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def floor_to_step(value, step):
    return (value / step).to_integral_value(rounding=ROUND_FLOOR) * step


def step_up(price, target_price, step, max_increase):
    """One increase: at most `max_increase` (a fraction) above the price, at least one
    rounding step, and never beyond the price that reaches the target."""
    if price <= 0:
        return target_price
    capped = max(floor_to_step(
        price * (ONE + max_increase), step), price + step)
    return min(target_price, capped)


def _ratio(numerator, denominator):
    return (numerator / denominator).quantize(RATIO, ROUND_HALF_UP)


def _pct(ratio):
    return f"{(ratio * 100).quantize(Decimal('0.1'), ROUND_HALF_UP)}%"


def _priority(net, cost, food_cost, target):
    if net <= cost:
        return "critical"  # every portion sold loses money
    if food_cost is None or food_cost - target > HIGH_GAP:
        return "high"
    return "medium"


def _assess(item, branch, organization, recipe, perf, target, step, cap):
    cost = recipe_cost(recipe, branch)
    price = effective_price(item, branch)
    net = net_price(price, organization)
    units = perf["units"] if perf else 0
    classification = perf["classification"] if perf else None
    food_cost = _ratio(cost.cost, net) if net > 0 else None

    row = {
        "menu_item": item.public_id, "name": item.name, "category": item.category.name,
        "current_price": quantize_money(price), "net_price": quantize_money(net),
        "unit_cost": cost.cost, "missing_costs": cost.missing, "food_cost_pct": food_cost,
        "classification": classification, "units_sold": units,
        "action": "none", "priority": "none", "suggested_price": None, "target_price": None,
        "suggested_food_cost_pct": None, "reaches_target": None, "price_increase_pct": None,
        "cost_change_pct": None, "static_impact": None, "reasons": [],
    }
    reasons = row["reasons"]

    if not cost.complete:
        row.update(action="fix_costs", priority="high")
        reasons.append(
            "No cost is known for " +
            ", ".join(cost.missing) + " at this branch. "
            "Receive stock for them so the dish can be costed."
        )
        return row

    after_tax = " after tax" if organization.prices_include_tax else ""
    reasons.append(
        f"Cost per portion is {quantize_money(cost.cost)} and the price brings in "
        f"{quantize_money(net)}{after_tax}, so food cost is "
        f"{_pct(food_cost) if food_cost is not None else 'undefined (no price set)'} "
        f"against a {_pct(target)} target."
    )
    if perf and perf["units"] > 0 and perf["cost_complete"] and perf["unit_cost"] > 0:
        change = (cost.cost / perf["unit_cost"] -
                  ONE).quantize(RATIO, ROUND_HALF_UP)
        row["cost_change_pct"] = change
        if abs(change) >= DRIFT_NOTICE:
            direction = "higher" if change > 0 else "lower"
            reasons.append(
                f"Cost per portion is now {_pct(abs(change))} {direction} than when these units were sold."
            )

    required_net = cost.cost / target
    required_price = (
        required_net * (ONE + organization.default_tax_rate)
        if organization.prices_include_tax else required_net
    )
    if price >= required_price:
        reasons.append("This is at or under the target: no change needed.")
        return row

    target_price = ceil_to_step(required_price, step)
    row["target_price"] = quantize_money(target_price)
    row["priority"] = _priority(net, cost.cost, food_cost, target)

    if classification == "dog":
        row["action"] = "review_or_remove"
        reasons.append(
            f"Few sales and a thin margin, so raising the price is unlikely to be the answer. "
            f"Check the recipe cost and portion size, reprice to {quantize_money(target_price)} "
            f"to reach the target, or consider removing it."
        )
        return row
    if classification == "puzzle":
        row["action"] = "hold"
        if row["priority"] != "critical":
            row["priority"] = "low"
        reasons.append(
            "Few sales but a good margin per portion: a higher price would likely sell even less. "
            "Promote it or trim its cost instead."
        )
        return row

    factor = STAR_CAP_FACTOR if classification == "star" else ONE
    max_increase = cap * factor
    suggested = step_up(price, target_price, step, max_increase)
    suggested_net = net_price(suggested, organization)
    row.update(
        action="raise_price",
        suggested_price=quantize_money(suggested),
        suggested_food_cost_pct=_ratio(cost.cost, suggested_net),
        reaches_target=suggested >= target_price,
        price_increase_pct=_ratio(
            suggested - price, price) if price > 0 else None,
        static_impact=quantize_money((suggested_net - net) * units),
    )
    if suggested >= target_price:
        reasons.append(
            f"A price of {quantize_money(suggested)} reaches the target.")
    else:
        reasons.append(
            f"A price of {quantize_money(target_price)} would reach the target. Increases are capped at "
            f"{_pct(max_increase)} per step so demand is not shocked, so this step proposes "
            f"{quantize_money(suggested)}."
        )
    if classification == "plowhorse":
        reasons.append(
            "A popular item with a thin margin: customers already buy it, so there is room to raise the price.")
    elif classification == "star":
        reasons.append(
            "A best seller with a good margin: keep the step small.")
    else:
        reasons.append(
            "There are no sales in this period to judge demand, so treat this as a low-confidence suggestion.")
    return row


def price_suggestions(branch, start_date, end_date, include_ok=False):
    settings = pricing_settings(branch)
    target, step, cap = (
        settings["target_food_cost_pct"], settings["price_rounding_step"], settings["max_price_increase_pct"],
    )
    sold = {row["menu_item"]: row for row in item_performance(
        branch, start_date, end_date)["items"]}
    organization = branch.organization
    unavailable = set(
        BranchMenuItem.objects.filter(
            branch=branch, is_available=False).values_list("menu_item_id", flat=True)
    )
    skipped = {"no_recipe": 0, "unavailable": 0}
    rows = []
    items = MenuItem.objects.filter(
        organization=organization, is_active=True).select_related("category")
    for item in items.order_by("name"):
        if item.pk in unavailable:
            skipped["unavailable"] += 1
            continue
        recipe = current_recipe(item)
        if recipe is None:
            skipped["no_recipe"] += 1
            continue
        rows.append(
            _assess(item, branch, organization, recipe,
                    sold.get(item.public_id), target, step, cap)
        )

    rows.sort(key=lambda r: (
        PRIORITY_RANK[r["priority"]], -(r["static_impact"] or ZERO), r["name"]))
    if not include_ok:
        rows = [row for row in rows if row["action"] != "none"]
    return {"suggestions": rows, "settings": settings, "skipped": skipped, "assumptions": ASSUMPTIONS}
