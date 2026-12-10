import uuid
from decimal import Decimal

import pytest

from apps.inventory.models import BranchStock
from apps.procurement import services
from apps.procurement.models import GoodsReceipt, PurchaseOrder

RECEIPTS = "/api/v1/goods-receipts/"


def body(main, supplier, order, item, packs="2", price="2600", **extra):
    data = {
        "branch": str(main.public_id), "supplier": str(supplier.public_id),
        "invoice_number": "inv-9",
        "lines": [{"supplier_item": str(item.public_id), "packs": packs, "unit_price": price}],
    }
    if order is not None:
        data["purchase_order"] = str(order.public_id)
    data.update(extra)
    return data


def placed(main, supplier, item, actor, packs=2):
    order = services.create_purchase_order(
        branch=main, supplier=supplier, actor=actor, lines=[
            {"supplier_item": item, "packs": packs}]
    )
    return services.place_order(purchase_order=order, actor=actor)


@pytest.mark.django_db
def test_a_storekeeper_receives_against_an_order_and_retries_are_safe(
    api_client, keeper, main, menu, supplier, sack
):
    order = placed(main, supplier, sack, keeper)
    api_client.force_authenticate(user=keeper)
    payload = body(main, supplier, order, sack, client_ref=str(uuid.uuid4()))
    first = api_client.post(RECEIPTS, payload, format="json")
    assert first.status_code == 201
    data = first.json()
    assert (data["invoice_number"], data["purchase_order_reference"], data["received_by"]) == (
        "INV-9", order.reference, "keeper",
    )
    line = data["lines"][0]
    assert (line["ordered_unit_price"], line["unit_price"],
            line["line_total"]) == ("2500.00", "2600.00", "5200.00")

    assert PurchaseOrder.objects.get(pk=order.pk).status == "received"
    assert BranchStock.objects.get(
        branch=main, ingredient=menu.flour).quantity == Decimal("110000")  # 10,000 + 2 sacks

    again = api_client.post(RECEIPTS, payload, format="json")
    assert again.status_code == 200 and again.json()[
        "public_id"] == data["public_id"]
    assert GoodsReceipt.objects.count() == 1
    assert BranchStock.objects.get(
        branch=main, ingredient=menu.flour).quantity == Decimal("110000")


@pytest.mark.django_db
def test_a_walk_in_purchase_needs_no_order_but_an_invoice_cannot_be_entered_twice(
    api_client, keeper, main, supplier, sack
):
    api_client.force_authenticate(user=keeper)
    assert api_client.post(RECEIPTS, body(
        main, supplier, None, sack), format="json").status_code == 201
    assert api_client.post(RECEIPTS, body(
        main, supplier, None, sack), format="json").status_code == 400
    assert GoodsReceipt.objects.count() == 1


@pytest.mark.django_db
def test_only_people_who_receive_stock_can_record_deliveries(
    api_client, make_user, main, bole, supplier, sack, keeper
):
    for name, role in (("w1", "Waiter"), ("c1", "Chef"), ("cash", "Cashier")):
        api_client.force_authenticate(user=make_user(name, role, main))
        assert api_client.post(RECEIPTS, body(
            main, supplier, None, sack), format="json").status_code == 403
    api_client.force_authenticate(user=keeper)
    assert api_client.post(RECEIPTS, body(
        bole, supplier, None, sack), format="json").status_code == 400
    assert GoodsReceipt.objects.count() == 0


@pytest.mark.django_db
def test_invalid_deliveries_are_rejected(api_client, keeper, main, supplier, sack, eggs):
    order = placed(main, supplier, sack, keeper)
    api_client.force_authenticate(user=keeper)
    for bad in (
        body(main, supplier, order, sack, price="-1"),
        body(main, supplier, order, sack, packs="0"),
        body(main, supplier, order, sack, price="10.555"),
        # not on this purchase order
        body(main, supplier, order, eggs),
        {**body(main, supplier, order, sack), "lines": []},
    ):
        assert api_client.post(RECEIPTS, bad, format="json").status_code == 400
    assert GoodsReceipt.objects.count() == 0


@pytest.mark.django_db
def test_receipts_are_listed_for_your_branches_only(api_client, make_user, keeper, main, bole, supplier, sack):
    api_client.force_authenticate(user=keeper)
    created = api_client.post(RECEIPTS, body(
        main, supplier, None, sack), format="json").json()
    assert len(api_client.get(RECEIPTS).json()["results"]) == 1
    assert len(api_client.get(
        f"{RECEIPTS}?invoice=inv-9").json()["results"]) == 1
    assert api_client.get(f"{RECEIPTS}?supplier=nope").status_code == 400

    api_client.force_authenticate(
        user=make_user("bm2", "Branch Manager", bole))
    assert api_client.get(RECEIPTS).json()["results"] == []
    assert api_client.get(
        f"{RECEIPTS}{created['public_id']}/").status_code == 404
