import uuid
from decimal import Decimal

import pytest

from apps.inventory.models import BranchStock
from apps.orders import services
from apps.orders.models import Order, Table
from apps.tenancy.models import Branch, Organization

ORDERS = "/api/v1/orders/"


def url(order, suffix=""):
    return f"{ORDERS}{order.public_id}/{suffix}"


@pytest.fixture
def waiter(make_user, main):
    return make_user("waiter", "Waiter", main)


@pytest.fixture
def chef(make_user, main):
    return make_user("chef", "Chef", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


def new_order(branch, table, **kwargs):
    order, _ = services.open_order(
        branch=branch, actor=None, channel="waiter", table=table, **kwargs)
    return order


def sent_order(branch, table, menu, quantity=1):
    order = new_order(branch, table)
    services.add_line(order=order, menu_item=menu.pizza, quantity=quantity)
    services.send_to_kitchen(order=order)
    return order


def open_payload(branch, table, **extra):
    return {"branch": str(branch.public_id), "channel": "waiter", "table": str(table.public_id), **extra}


# ---------- creating ----------

@pytest.mark.django_db
def test_orders_require_login(api_client):
    assert api_client.get(ORDERS).status_code == 401


@pytest.mark.django_db
def test_waiter_opens_an_order_at_their_own_branch(api_client, waiter, main, table):
    api_client.force_authenticate(user=waiter)
    response = api_client.post(
        ORDERS, open_payload(main, table), format="json")
    assert response.status_code == 201
    body = response.json()
    assert (body["status"], body["number"],
            body["created_by"]) == ("draft", 1, "waiter")
    assert body["table_label"] == "T1"


@pytest.mark.django_db
def test_cannot_open_an_order_at_another_branch(api_client, waiter, bole):
    other_table = Table.objects.create(branch=bole, label="B1")
    api_client.force_authenticate(user=waiter)
    response = api_client.post(ORDERS, open_payload(
        bole, other_table), format="json")
    assert response.status_code == 400
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_chef_cannot_open_orders(api_client, chef, main, table):
    api_client.force_authenticate(user=chef)
    assert api_client.post(ORDERS, open_payload(
        main, table), format="json").status_code == 403


@pytest.mark.django_db
def test_a_repeated_client_ref_returns_the_original_order(api_client, waiter, main, table):
    api_client.force_authenticate(user=waiter)
    payload = open_payload(main, table, client_ref=str(uuid.uuid4()))
    first = api_client.post(ORDERS, payload, format="json")
    second = api_client.post(ORDERS, payload, format="json")
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["public_id"] == second.json()["public_id"]
    assert Order.objects.count() == 1


# ---------- lines ----------

@pytest.mark.django_db
def test_waiter_adds_and_removes_lines(api_client, waiter, main, table, menu):
    order = new_order(main, table)
    api_client.force_authenticate(user=waiter)
    added = api_client.post(
        url(order, "lines/"),
        {"menu_item": str(menu.pizza.public_id),
         "quantity": 2, "notes": "no onions"},
        format="json",
    )
    assert added.status_code == 201
    body = added.json()
    assert body["total"] == "200.00" and body["lines"][0]["notes"] == "no onions"

    line_id = body["lines"][0]["public_id"]
    removed = api_client.delete(url(order, f"lines/{line_id}/"))
    assert removed.status_code == 200
    assert removed.json()["lines"] == [] and removed.json()["total"] == "0.00"
    assert api_client.delete(
        url(order, f"lines/{uuid.uuid4()}/")).status_code == 404
    assert api_client.delete(
        url(order, "lines/not-a-uuid/")).status_code == 404


@pytest.mark.django_db
def test_invalid_lines_are_rejected(api_client, waiter, main, table, menu):
    order = new_order(main, table)
    api_client.force_authenticate(user=waiter)
    for bad in (
        {"menu_item": str(menu.pizza.public_id), "quantity": 0},
        {"menu_item": str(menu.pizza.public_id), "quantity": 101},
        {"menu_item": str(uuid.uuid4()), "quantity": 1},
    ):
        assert api_client.post(url(order, "lines/"), bad,
                               format="json").status_code == 400
    assert order.lines.count() == 0


@pytest.mark.django_db
def test_chef_cannot_add_lines(api_client, chef, main, table, menu):
    order = new_order(main, table)
    api_client.force_authenticate(user=chef)
    response = api_client.post(
        url(order, "lines/"), {"menu_item": str(menu.pizza.public_id), "quantity": 1}, format="json"
    )
    assert response.status_code == 403


# ---------- the kitchen flow ----------

@pytest.mark.django_db
def test_who_may_do_what_through_the_kitchen_flow(api_client, waiter, chef, main, table, menu):
    order = new_order(main, table)
    services.add_line(order=order, menu_item=menu.pizza, quantity=1)

    api_client.force_authenticate(user=waiter)
    assert api_client.post(url(order, "send/")).status_code == 200
    assert api_client.post(
        url(order, "send/")).status_code == 400  # already sent
    # waiters don't run the kitchen
    assert api_client.post(url(order, "ready/")).status_code == 403

    api_client.force_authenticate(user=chef)
    assert api_client.post(url(order, "serve/")
                           ).status_code == 403  # chefs don't serve
    ready = api_client.post(url(order, "ready/"))
    assert ready.status_code == 200 and ready.json()["status"] == "ready"

    api_client.force_authenticate(user=waiter)
    served = api_client.post(url(order, "serve/"))
    assert served.status_code == 200 and served.json()["status"] == "served"


@pytest.mark.django_db
def test_an_empty_order_cannot_be_sent(api_client, waiter, main, table):
    order = new_order(main, table)
    api_client.force_authenticate(user=waiter)
    assert api_client.post(url(order, "send/")).status_code == 400


@pytest.mark.django_db
def test_costs_never_appear_in_order_responses(api_client, waiter, main, table, menu):
    order = sent_order(main, table, menu)
    api_client.force_authenticate(user=waiter)
    assert "cost" not in api_client.get(url(order)).content.decode()


# ---------- cancelling ----------

@pytest.mark.django_db
def test_waiter_can_cancel_a_draft_but_not_a_sent_order(api_client, waiter, main, table, menu):
    api_client.force_authenticate(user=waiter)
    draft = new_order(main, table)
    cancelled = api_client.post(
        url(draft, "cancel/"), {"reason": "Guest left"}, format="json")
    assert cancelled.status_code == 200 and cancelled.json()[
        "status"] == "cancelled"

    sent = sent_order(main, table, menu)
    assert api_client.post(
        url(sent, "cancel/"), {"reason": "Oops"}, format="json").status_code == 403


@pytest.mark.django_db
def test_manager_cancels_a_sent_order_and_stock_comes_back(api_client, manager, main, table, menu):
    sent = sent_order(main, table, menu, quantity=2)
    assert BranchStock.objects.get(
        branch=main, ingredient=menu.flour).quantity == Decimal("9600")
    api_client.force_authenticate(user=manager)
    assert api_client.post(url(sent, "cancel/"), {},
                           format="json").status_code == 400  # reason needed
    response = api_client.post(
        url(sent, "cancel/"), {"reason": "Kitchen fire"}, format="json")
    assert response.status_code == 200
    assert BranchStock.objects.get(
        branch=main, ingredient=menu.flour).quantity == Decimal("10000")


# ---------- visibility ----------

@pytest.mark.django_db
def test_orders_of_other_branches_and_organizations_do_not_exist_for_you(
    api_client, waiter, main, bole, table
):
    mine = new_order(main, table)
    other_table = Table.objects.create(branch=bole, label="B1")
    elsewhere = new_order(bole, other_table)
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign_branch = Branch.objects.create(
        organization=rival, name="X", code="X")
    foreign_table = Table.objects.create(branch=foreign_branch, label="X1")
    foreign = new_order(foreign_branch, foreign_table)

    api_client.force_authenticate(user=waiter)
    listed = api_client.get(ORDERS).json()["results"]
    assert [o["public_id"] for o in listed] == [str(mine.public_id)]
    assert api_client.get(url(elsewhere)).status_code == 404
    assert api_client.get(url(foreign)).status_code == 404
    assert api_client.post(url(elsewhere, "send/")).status_code == 404


@pytest.mark.django_db
def test_order_list_filters_validate_their_input(api_client, waiter):
    api_client.force_authenticate(user=waiter)
    assert api_client.get(f"{ORDERS}?status=bogus").status_code == 400
    assert api_client.get(f"{ORDERS}?branch=nope").status_code == 400


@pytest.mark.django_db
def test_tables_are_scoped_to_your_branches(api_client, waiter, main, bole, table):
    Table.objects.create(branch=bole, label="B1")
    api_client.force_authenticate(user=waiter)
    labels = [t["label"]
              for t in api_client.get("/api/v1/tables/").json()["results"]]
    assert labels == ["T1"]


@pytest.mark.django_db
def test_lines_keep_the_order_they_were_added_even_after_one_is_updated(
    api_client, waiter, main, table, menu
):
    order = new_order(main, table)
    for note in ("first", "second", "third"):
        services.add_line(order=order, menu_item=menu.pizza,
                          quantity=1, notes=note)
    # An UPDATE writes a new row version, which Postgres may store after the others.
    order.lines.filter(notes="first").update(notes="first (edited)")
    api_client.force_authenticate(user=waiter)
    lines = api_client.get(url(order)).json()["lines"]
    assert [line["notes"] for line in lines] == [
        "first (edited)", "second", "third"]
