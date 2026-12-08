import pytest

from apps.tenancy.business_day import business_date

from .helpers import add_dish, sell


@pytest.fixture
def today(main):
    return business_date(main)


@pytest.fixture
def full_menu(org, main, table, menu):
    """Four dishes with hand-computable numbers. Prices EXCLUDE tax here, so revenue = price x units.

        Burger  price 100  cost 20  margin  80  sold 10
        Fries   price  30  cost 10  margin  20  sold 12
        Steak   price 300  cost 50  margin 250  sold  2
        Soup    price  20  cost 30  margin -10  sold  1
    """
    org.prices_include_tax = False
    org.save()
    dishes = {
        "Burger": add_dish(org, menu, "Burger", "100", 400),
        "Fries": add_dish(org, menu, "Fries", "30", 200),
        "Steak": add_dish(org, menu, "Steak", "300", 1000),
        "Soup": add_dish(org, menu, "Soup", "20", 600),
    }
    for name, quantity in (("Burger", 10), ("Fries", 12), ("Steak", 2), ("Soup", 1)):
        sell(main, table, dishes[name], quantity)
    return dishes


@pytest.fixture
def scenario(org, main, table, menu):
    """Dishes with hand-computable numbers (prices exclude tax; flour costs 0.05 per gram).
    The default sells Pasta 40 (cost 20) x10, Salad 100 (cost 20) x10, Cake 60 (cost 5) x1, Tea 10 (cost 2) x1."""
    from apps.inventory.services import receive_stock

    org.prices_include_tax = False
    org.save()
    menu.pizza.is_active = False  # keep the shared fixture's Pizza out of these numbers
    menu.pizza.save()
    receive_stock(branch=main, ingredient=menu.flour,
                  quantity=100000, unit_cost="0.05")

    def build(salad_grams=400, cake=("60", 100)):
        dishes = {
            "Pasta": add_dish(org, menu, "Pasta", "40", 400),
            "Salad": add_dish(org, menu, "Salad", "100", salad_grams),
            "Cake": add_dish(org, menu, "Cake", cake[0], cake[1]),
            "Tea": add_dish(org, menu, "Tea", "10", 40),
        }
        for name, quantity in (("Pasta", 10), ("Salad", 10), ("Cake", 1), ("Tea", 1)):
            sell(main, table, dishes[name], quantity)
        return dishes

    return build
