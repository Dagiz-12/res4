import pytest

from apps.inventory.models import Ingredient
from apps.procurement import services
from apps.procurement.models import Supplier


@pytest.fixture
def owner(make_user):
    return make_user("owner", "Owner")


@pytest.fixture
def keeper(make_user, main):
    return make_user("keeper", "Storekeeper", main)


@pytest.fixture
def supplier(org):
    return Supplier.objects.create(organization=org, name="Abebe Mills")


@pytest.fixture
def sack(supplier, menu, owner):
    """A 50 kg sack of flour at 2500: 0.05 per gram, the cost the menu fixture bought flour at."""
    return services.add_supplier_item(
        supplier=supplier, ingredient=menu.flour, pack_quantity=50, pack_unit="kg", price="2500", actor=owner
    )


@pytest.fixture
def eggs(org, supplier, owner):
    ingredient = Ingredient.objects.create(
        organization=org, name="Eggs", base_unit="pcs")
    return services.add_supplier_item(
        supplier=supplier, ingredient=ingredient, pack_quantity=30, pack_unit="pcs", price="450",
        actor=owner, description="Tray of 30",
    )


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)
