import uuid

import pytest

from apps.orders import services as orders
from apps.orders.models import Table
from apps.payments import services
from apps.payments.models import Payment

DRAWERS = "/api/v1/drawers/"
PAYMENTS = "/api/v1/payments/"


def pay_url(order):
    return f"/api/v1/orders/{order.public_id}/payments/"


@pytest.fixture
def cashier(make_user, main):
    return make_user("cashier", "Cashier", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


@pytest.fixture
def sent_order(main, table, menu):
    order, _ = orders.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    orders.add_line(order=order, menu_item=menu.pizza,
                    quantity=2)  # total 200.00
    return orders.send_to_kitchen(order=order)


# ---------- who may do what ----------

@pytest.mark.django_db
def test_payment_endpoints_require_login(api_client, sent_order):
    assert api_client.get(DRAWERS).status_code == 401
    assert api_client.post(pay_url(sent_order), {},
                           format="json").status_code == 401


@pytest.mark.django_db
def test_roles_without_payment_rights_are_refused(api_client, make_user, main, sent_order):
    for name, role in (("waiter", "Waiter"), ("chef", "Chef"), ("store", "Storekeeper")):
        api_client.force_authenticate(user=make_user(name, role, main))
        body = {"branch": str(main.public_id)}
        assert api_client.post(DRAWERS, body, format="json").status_code == 403
        card = {"method": "card", "amount": "10", "reference": "X"}
        assert api_client.post(pay_url(sent_order), card,
                               format="json").status_code == 403
        assert api_client.get(PAYMENTS).status_code == 403


@pytest.mark.django_db
def test_cashiers_cannot_review_branch_takings(api_client, cashier):
    api_client.force_authenticate(user=cashier)
    assert api_client.get(PAYMENTS).status_code == 403
    assert api_client.get(DRAWERS).status_code == 403


# ---------- drawers ----------

@pytest.mark.django_db
def test_cashier_opens_one_drawer_and_can_look_it_up(api_client, cashier, main):
    api_client.force_authenticate(user=cashier)
    assert api_client.get(f"{DRAWERS}current/").status_code == 404
    body = {"branch": str(main.public_id), "opening_float": "500"}
    first = api_client.post(DRAWERS, body, format="json")
    assert first.status_code == 201
    opened = first.json()
    assert opened["status"] == "open" and opened["cashier"] == "cashier"
    assert "expected_cash" not in opened and "variance" not in opened
    assert api_client.post(DRAWERS, body, format="json").status_code == 400
    assert api_client.get(
        f"{DRAWERS}current/").json()["public_id"] == opened["public_id"]


@pytest.mark.django_db
def test_cannot_open_a_drawer_at_another_branch(api_client, cashier, bole):
    api_client.force_authenticate(user=cashier)
    assert api_client.post(DRAWERS, {"branch": str(
        bole.public_id)}, format="json").status_code == 400


@pytest.mark.django_db
def test_blind_close_cashier_sees_no_variance_but_the_manager_does(
    api_client, cashier, manager, main, sent_order
):
    drawer = services.open_drawer(
        branch=main, cashier=cashier, opening_float="500")
    services.record_payment(
        order=sent_order, method="cash", amount="200", actor=cashier)
    close = f"{DRAWERS}{drawer.public_id}/close/"

    api_client.force_authenticate(user=cashier)
    closed = api_client.post(close, {"counted_cash": "690"}, format="json")
    assert closed.status_code == 200
    body = closed.json()
    assert body["status"] == "closed" and body["counted_cash"] == "690.00"
    assert "expected_cash" not in body and "variance" not in body
    assert api_client.post(
        close, {"counted_cash": "690"}, format="json").status_code == 400

    api_client.force_authenticate(user=manager)
    listed = api_client.get(DRAWERS).json()["results"][0]
    assert listed["expected_cash"] == "700.00" and listed["variance"] == "-10.00"


@pytest.mark.django_db
def test_nobody_can_close_someone_elses_drawer(api_client, make_user, main, cashier):
    drawer = services.open_drawer(
        branch=main, cashier=cashier, opening_float="100")
    api_client.force_authenticate(user=make_user("cashier2", "Cashier", main))
    response = api_client.post(
        f"{DRAWERS}{drawer.public_id}/close/", {"counted_cash": "100"}, format="json")
    assert response.status_code == 404
    assert api_client.post(f"{DRAWERS}not-a-uuid/close/",
                           {"counted_cash": "1"}, format="json").status_code == 404


# ---------- taking payment ----------

@pytest.mark.django_db
def test_cashier_takes_cash_and_the_order_is_settled(api_client, cashier, main, sent_order):
    services.open_drawer(branch=main, cashier=cashier, opening_float="500")
    api_client.force_authenticate(user=cashier)
    response = api_client.post(
        pay_url(sent_order), {"method": "cash", "amount": "200", "tendered": "500"}, format="json"
    )
    assert response.status_code == 201
    body = response.json()
    assert body["payment"]["change_due"] == "300.00"
    assert body["order"]["payment_status"] == "paid" and body["order"]["balance_due"] == "0.00"
    assert body["order"]["status"] == "in_kitchen"


@pytest.mark.django_db
def test_a_retried_request_is_not_charged_twice(api_client, cashier, main, sent_order):
    services.open_drawer(branch=main, cashier=cashier, opening_float="0")
    api_client.force_authenticate(user=cashier)
    payload = {"method": "cash", "amount": "50",
               "client_ref": str(uuid.uuid4())}
    first = api_client.post(pay_url(sent_order), payload, format="json")
    second = api_client.post(pay_url(sent_order), payload, format="json")
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["payment"]["public_id"] == second.json()[
        "payment"]["public_id"]
    assert Payment.objects.count() == 1
    assert second.json()["order"]["amount_paid"] == "50.00"


@pytest.mark.django_db
def test_invalid_payments_are_rejected(api_client, cashier, main, sent_order):
    services.open_drawer(branch=main, cashier=cashier, opening_float="0")
    api_client.force_authenticate(user=cashier)
    for bad in (
        {"method": "card", "amount": "50"},        # no reference
        {"method": "cash", "amount": "0"},
        {"method": "cash", "amount": "50.555"},    # too many decimals
        {"method": "cash", "amount": "500"},       # more than the balance
        {"method": "bitcoin", "amount": "50"},
    ):
        assert api_client.post(pay_url(sent_order), bad,
                               format="json").status_code == 400
    assert Payment.objects.count() == 0


@pytest.mark.django_db
def test_cash_without_an_open_drawer_is_refused(api_client, cashier, sent_order):
    api_client.force_authenticate(user=cashier)
    response = api_client.post(pay_url(sent_order), {
                               "method": "cash", "amount": "50"}, format="json")
    assert response.status_code == 400


@pytest.mark.django_db
def test_cashier_cannot_take_payment_for_another_branchs_order(api_client, cashier, bole, menu):
    other_table = Table.objects.create(branch=bole, label="B1")
    order, _ = orders.open_order(
        branch=bole, actor=None, channel="waiter", table=other_table)
    orders.add_line(order=order, menu_item=menu.pizza, quantity=1)
    orders.send_to_kitchen(order=order)
    api_client.force_authenticate(user=cashier)
    card = {"method": "card", "amount": "10", "reference": "ZZ-1"}
    assert api_client.post(pay_url(order), card,
                           format="json").status_code == 404


@pytest.mark.django_db
def test_a_pay_first_takeaway_goes_to_the_kitchen_when_the_api_payment_completes(
    api_client, cashier, main, menu
):
    services.open_drawer(branch=main, cashier=cashier, opening_float="0")
    order, _ = orders.open_order(
        branch=main, actor=cashier, channel="takeaway")
    orders.add_line(order=order, menu_item=menu.pizza, quantity=1)
    held = orders.send_to_kitchen(order=order, actor=cashier)
    assert held.status == "awaiting_payment"
    api_client.force_authenticate(user=cashier)
    response = api_client.post(
        pay_url(order), {"method": "mobile_money", "amount": "100", "reference": "TXN-77"}, format="json"
    )
    assert response.status_code == 201
    assert response.json()["order"]["status"] == "in_kitchen"


# ---------- reviewing ----------

@pytest.mark.django_db
def test_manager_reviews_payments_with_validated_filters(
    api_client, manager, cashier, main, sent_order
):
    services.open_drawer(branch=main, cashier=cashier, opening_float="0")
    services.record_payment(
        order=sent_order, method="cash", amount="80", actor=cashier)
    api_client.force_authenticate(user=manager)
    body = api_client.get(PAYMENTS).json()
    assert len(body["results"]) == 1 and "next" in body
    assert body["results"][0]["received_by"] == "cashier" and body["results"][0]["method"] == "cash"
    assert api_client.get(f"{PAYMENTS}?method=bogus").status_code == 400
    assert api_client.get(f"{PAYMENTS}?order=nope").status_code == 400
    assert len(api_client.get(
        f"{PAYMENTS}?method=card").json()["results"]) == 0
