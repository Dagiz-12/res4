import pytest

from apps.audit.models import AuditEntry
from apps.procurement import services

SUPPLIERS = "/api/v1/suppliers/"
ITEMS = "/api/v1/supplier-items/"


@pytest.mark.django_db
def test_supplier_endpoints_need_the_right_roles(api_client, make_user, main, supplier):
    assert api_client.get(SUPPLIERS).status_code == 401
    api_client.force_authenticate(user=make_user("w1", "Waiter", main))
    assert api_client.get(SUPPLIERS).status_code == 403
    assert api_client.get(ITEMS).status_code == 403
    api_client.force_authenticate(user=make_user("k2", "Storekeeper", main))
    assert api_client.get(SUPPLIERS).status_code == 200  # may look
    assert api_client.post(
        SUPPLIERS, {"name": "Sneaky"}, format="json").status_code == 403  # may not touch


@pytest.mark.django_db
def test_branch_managers_can_look_but_not_edit_the_shared_supplier_data(api_client, manager, supplier, sack):
    api_client.force_authenticate(user=manager)
    assert len(api_client.get(SUPPLIERS).json()["results"]) == 1
    assert api_client.post(
        SUPPLIERS, {"name": "New"}, format="json").status_code == 403
    assert api_client.patch(f"{SUPPLIERS}{supplier.public_id}/",
                            {"phone": "1"}, format="json").status_code == 403
    assert api_client.post(f"{ITEMS}{sack.public_id}/price/",
                           {"price": "1"}, format="json").status_code == 403


@pytest.mark.django_db
def test_the_owner_manages_suppliers_and_it_is_audited(api_client, owner, supplier):
    api_client.force_authenticate(user=owner)
    created = api_client.post(
        SUPPLIERS, {"name": "  Fresh Dairy ", "payment_terms": "Net 14"}, format="json")
    assert created.status_code == 201 and created.json()[
        "name"] == "Fresh Dairy"
    assert api_client.post(
        SUPPLIERS, {"name": "FRESH DAIRY"}, format="json").status_code == 400
    url = f"{SUPPLIERS}{created.json()['public_id']}/"
    assert api_client.patch(
        url, {"phone": "0911"}, format="json").status_code == 200
    entry = AuditEntry.objects.get(action="supplier.updated")
    assert (entry.before, entry.after) == ({"phone": ""}, {"phone": "0911"})
    assert AuditEntry.objects.filter(action="supplier.created").count() == 1


@pytest.mark.django_db
def test_another_organizations_suppliers_do_not_exist_for_you(api_client, owner):
    from apps.procurement.models import Supplier
    from apps.tenancy.models import Organization

    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Supplier.objects.create(
        organization=rival, name="Secret Supplier")
    api_client.force_authenticate(user=owner)
    assert api_client.get(
        f"{SUPPLIERS}{foreign.public_id}/").status_code == 404
    assert "Secret" not in str(api_client.get(SUPPLIERS).json())


@pytest.mark.django_db
def test_supplier_items_show_the_pack_arithmetic(api_client, keeper, supplier, sack, eggs):
    api_client.force_authenticate(user=keeper)
    body = api_client.get(ITEMS).json()
    rows = {row["ingredient_name"]: row for row in body["results"]}
    flour, egg = rows["Flour"], rows["Eggs"]
    assert (flour["current_price"], flour["base_units_per_pack"], flour["cost_per_base_unit"]) == (
        "2500.00", "50000.000", "0.050000",
    )
    assert (egg["pack_unit"], egg["cost_per_base_unit"]) == (
        "pcs", "15.000000")  # 450 for 30 eggs
    assert len(api_client.get(
        f"{ITEMS}?supplier={supplier.public_id}").json()["results"]) == 2
    assert api_client.get(f"{ITEMS}?supplier=nope").status_code == 400
    assert api_client.get(f"{ITEMS}?ingredient=nope").status_code == 400


@pytest.mark.django_db
def test_creating_items_and_changing_prices_keeps_a_history(api_client, owner, keeper, supplier, menu):
    new = {
        "supplier": str(supplier.public_id), "ingredient": str(menu.cheese.public_id),
        "pack_quantity": "5", "pack_unit": "kg", "price": "1500",
    }
    api_client.force_authenticate(user=keeper)
    assert api_client.post(ITEMS, new, format="json").status_code == 403

    api_client.force_authenticate(user=owner)
    created = api_client.post(ITEMS, new, format="json")
    assert created.status_code == 201 and created.json()[
        "cost_per_base_unit"] == "0.300000"
    # wrong unit, duplicate, negative
    for bad in ({**new, "pack_unit": "l"}, {**new}, {**new, "price": "-1"}):
        assert api_client.post(ITEMS, bad, format="json").status_code == 400

    item_url = f"{ITEMS}{created.json()['public_id']}/"
    changed = api_client.post(
        f"{item_url}price/", {"price": "1600", "note": "New season"}, format="json")
    assert changed.status_code == 200 and changed.json()[
        "current_price"] == "1600.00"
    assert api_client.post(
        f"{item_url}price/", {"price": "1600"}, format="json").status_code == 400

    history = api_client.get(f"{item_url}prices/").json()
    assert [(row["price"], row["source"], row["change_pct"]) for row in history] == [
        ("1600.00", "manual", "0.0667"), ("1500.00", "manual", None),
    ]
    assert history[0]["recorded_by"] == "owner" and history[0]["note"] == "New season"
