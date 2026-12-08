from decimal import Decimal

from apps.catalog.models import MenuItem
from apps.orders import services as orders
from apps.recipes.services import create_recipe_version


def add_dish(org, menu, name, price, grams=None):
    """A menu item whose recipe is `grams` of flour (0.05 per gram); no recipe if grams is None."""
    item = MenuItem.objects.create(
        organization=org, category=menu.category, name=name, base_price=Decimal(
            price)
    )
    if grams:
        create_recipe_version(menu_item=item, lines=[
                              {"ingredient": menu.flour, "quantity": grams}])
    return item


def sell(branch, table, item, quantity=1):
    order, _ = orders.open_order(
        branch=branch, actor=None, channel="waiter", table=table)
    orders.add_line(order=order, menu_item=item, quantity=quantity)
    return orders.send_to_kitchen(order=order)


def by_name(report):
    return {row["name"]: row for row in report["items"]}
