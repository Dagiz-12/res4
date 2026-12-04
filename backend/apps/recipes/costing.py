from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from apps.catalog.pricing import effective_price, net_price
from apps.core.money import quantize_cost, quantize_money
from apps.inventory.models import BranchStock

ONE = Decimal(1)
HUNDRED = Decimal(100)
RATIO = Decimal("0.0001")  # 0.4600 means 46%


def current_recipe(menu_item):
    return menu_item.recipes.order_by("-version").first()


def gross_per_portion(line, yield_portions):
    """Base units pulled from stock for ONE portion sold, prep waste included.

    Waste is a share of what leaves stock: at 20% waste, 100 g of usable onion
    costs 100 / (1 - 0.20) = 125 g of onion.
    """
    usable = line.quantity / yield_portions
    return usable / (ONE - line.waste_pct / HUNDRED)


@dataclass(frozen=True)
class CostLine:
    ingredient: object
    quantity: Decimal  # base units per portion, waste included
    unit_cost: Decimal
    cost: Decimal


@dataclass(frozen=True)
class RecipeCost:
    version: int
    cost: Decimal  # per portion
    lines: list
    missing: list  # names of ingredients with no known cost at this branch

    @property
    def complete(self):
        return not self.missing


@dataclass(frozen=True)
class ItemEconomics:
    price: Decimal
    net_price: Decimal
    cost: RecipeCost
    margin: Decimal
    margin_pct: Optional[Decimal]
    food_cost_pct: Optional[Decimal]


def recipe_cost(recipe, branch):
    lines = list(recipe.lines.select_related("ingredient"))
    stock = {
        row.ingredient_id: row
        for row in BranchStock.objects.filter(
            branch=branch, ingredient_id__in=[
                line.ingredient_id for line in lines]
        )
    }
    total, detail, missing = Decimal(0), [], []
    for line in lines:
        quantity = gross_per_portion(line, recipe.yield_portions)
        row = stock.get(line.ingredient_id)
        unit_cost = row.avg_cost if row else Decimal(0)
        if unit_cost <= 0:
            missing.append(line.ingredient.name)
        cost = quantity * unit_cost
        total += cost  # sum the unrounded values; round once, at the end
        detail.append(CostLine(line.ingredient, quantity, unit_cost, cost))
    return RecipeCost(recipe.version, quantize_cost(total), detail, missing)


def item_economics(menu_item, branch, recipe=None):
    recipe = recipe or current_recipe(menu_item)
    if recipe is None:
        return None
    cost = recipe_cost(recipe, branch)
    price = effective_price(menu_item, branch)
    net = net_price(price, menu_item.organization)
    margin = net - cost.cost
    return ItemEconomics(
        price=price,
        net_price=quantize_money(net),
        cost=cost,
        margin=quantize_money(margin),
        margin_pct=(margin / net).quantize(RATIO,
                                           ROUND_HALF_UP) if net > 0 else None,
        food_cost_pct=(cost.cost / net).quantize(RATIO,
                                                 ROUND_HALF_UP) if net > 0 else None,
    )
