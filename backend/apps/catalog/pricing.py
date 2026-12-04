from decimal import Decimal

from .models import BranchMenuItem


def effective_price(menu_item, branch):
    entry = BranchMenuItem.objects.filter(
        branch=branch, menu_item=menu_item).first()
    if entry is not None and entry.price is not None:
        return entry.price
    return menu_item.base_price


def net_price(price, organization):
    """Revenue excluding tax. Margins must be computed on this, not the menu price."""
    if organization.prices_include_tax:
        return price / (Decimal(1) + organization.default_tax_rate)
    return price
