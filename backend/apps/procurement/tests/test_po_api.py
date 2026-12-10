import uuid
from datetime import timedelta

import pytest

from apps.procurement import services
from apps.procurement.models import PurchaseOrder, Supplier
from apps.tenancy.business_day import business_date

POS = "/api/v1/purchase-orders/"


def payload(main, supplier, item, packs="2", **extra):
    return {
        "branch": str(main.public_id), "supplier": str(supplier.public_id),
        "lines": [{"supplier_item": str(item.public_id), "packs": packs}], **extra,
    }


def drafted(main, supplier, item, actor, packs=2):
    return services.create_purchase_order(
        branch=main, supplier=supplier, actor=actor, lines=[
            {"supplier_item": item, "packs": packs}]
    )


@pytest.mark.django_db
def test_a_storekeeper_drafts_an_order_with_frozen_prices(api_client, keeper, main, supplier, sack):
    assert api_client.post(POS, payload(
        main, supplier, sack), format="json").status_code == 401
    api_client.force_authenticate(user=keeper)
    response = api_client.post(POS, payload(
        main, supplier, sack, notes="Weekly"), format="json")
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "draft" and body["reference"].startswith(
        "PO-") and body["created_by"] == "keeper"
    assert body["total"] == "5000.00" and body["notes"] == "Weekly"
    line = body["lines"][0]
    assert (line["ingredient_name"], line["unit_price"], line["packs_ordered"], line["line_total"]) == (
        "Flour", "2500.00", "2.000", "5000.00",
    )


@pytest.mark.django_db
def test_waiters_cannot_use_procurement_at_all(api_client, make_user, main, supplier, sack):
    api_client.force_authenticate(user=make_user("w1", "Waiter", main))
    assert api_client.get(POS).status_code == 403
    assert api_client.post(POS, payload(
        main, supplier, sack), format="json").status_code == 403


@pytest.mark.django_db
def test_storekeepers_draft_and_managers_place(api_client, keeper, manager, main, supplier, sack):
    order = drafted(main, supplier, sack, keeper)
    url = f"{POS}{order.public_id}/place/"
    api_client.force_authenticate(user=keeper)
    assert api_client.post(url).status_code == 403
    api_client.force_authenticate(user=manager)
    placed = api_client.post(url)
    assert placed.status_code == 200
    assert (placed.json()["status"], placed.json()
            ["ordered_by"]) == ("ordered", "bm")
    assert api_client.post(url).status_code == 400  # already placed


@pytest.mark.django_db
def test_managers_cancel_drafts_and_close_open_orders_with_a_reason(
    api_client, keeper, manager, main, supplier, sack
):
    api_client.force_authenticate(user=manager)
    draft = drafted(main, supplier, sack, keeper)
    cancel = f"{POS}{draft.public_id}/cancel/"
    # a reason is required
    assert api_client.post(cancel, {}, format="json").status_code == 400
    done = api_client.post(cancel, {"reason": "Not needed"}, format="json")
    assert done.status_code == 200 and done.json()["status"] == "cancelled"

    open_order = services.place_order(purchase_order=drafted(
        main, supplier, sack, keeper), actor=manager)
    closed = api_client.post(
        f"{POS}{open_order.public_id}/close/", {"reason": "Supplier is out"}, format="json")
    assert closed.status_code == 200
    assert (closed.json()["status"], closed.json()[
            "closed_reason"]) == ("closed", "Supplier is out")


@pytest.mark.django_db
def test_invalid_orders_are_rejected_and_nothing_is_created(
    api_client, org, keeper, main, bole, supplier, sack, menu, owner
):
    other = Supplier.objects.create(organization=org, name="Other Supplier")
    theirs = services.add_supplier_item(
        supplier=other, ingredient=menu.cheese, pack_quantity=1, pack_unit="kg", price="300", actor=owner
    )
    yesterday = (business_date(main) - timedelta(days=1)).isoformat()
    api_client.force_authenticate(user=keeper)
    for bad in (
        {**payload(main, supplier, sack), "lines": []},
        {**payload(main, supplier, sack), "lines": [
            {"supplier_item": str(sack.public_id), "packs": "1"},
            {"supplier_item": str(sack.public_id), "packs": "2"},
        ]},
        # sold by someone else
        payload(main, supplier, theirs),
        # not the storekeeper's branch
        payload(bole, supplier, sack),
        payload(main, supplier, sack, packs="0"),
        {**payload(main, supplier, sack),
         "lines": [{"supplier_item": str(uuid.uuid4()), "packs": "1"}]},
        payload(main, supplier, sack, expected_at=yesterday),
    ):
        assert api_client.post(POS, bad, format="json").status_code == 400
    assert PurchaseOrder.objects.count() == 0


@pytest.mark.django_db
def test_orders_of_other_branches_do_not_exist_for_you(
    api_client, make_user, keeper, main, bole, supplier, sack
):
    order = drafted(main, supplier, sack, keeper)
    api_client.force_authenticate(
        user=make_user("bm2", "Branch Manager", bole))
    assert api_client.get(POS).json()["results"] == []
    assert api_client.get(f"{POS}{order.public_id}/").status_code == 404
    assert api_client.post(f"{POS}{order.public_id}/place/").status_code == 404


@pytest.mark.django_db
def test_the_order_list_filters_and_validates_its_input(api_client, keeper, manager, main, supplier, sack):
    drafted(main, supplier, sack, keeper)
    services.place_order(purchase_order=drafted(
        main, supplier, sack, keeper), actor=manager)
    api_client.force_authenticate(user=manager)
    assert len(api_client.get(POS).json()["results"]) == 2
    assert len(api_client.get(f"{POS}?status=draft").json()["results"]) == 1
    assert len(api_client.get(
        f"{POS}?supplier={supplier.public_id}").json()["results"]) == 2
    assert api_client.get(f"{POS}?status=bogus").status_code == 400
    assert api_client.get(f"{POS}?branch=nope").status_code == 400
