import pytest

from apps.orders import services as orders
from apps.orders.models import Order
from apps.payments import services

REFUNDS = "/api/v1/refunds/"


def refund_url(order):
    return f"/api/v1/orders/{order.public_id}/refunds/"


@pytest.fixture
def cashier(make_user, main):
    return make_user("cashier", "Cashier", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


@pytest.fixture
def owed_order(main, kitchen_order, cashier, manager):
    """Paid 200 in cash, then one pizza voided: 100.00 is owed back. The manager has a drawer."""
    services.open_drawer(branch=main, cashier=cashier, opening_float="0")
    services.open_drawer(branch=main, cashier=manager, opening_float="500")
    services.record_payment(order=kitchen_order,
                            method="cash", amount="200", actor=cashier)
    line = kitchen_order.lines.order_by("id").first()
    request = orders.request_void(
        order=kitchen_order, line=line, reason="Wrong dish", actor=manager)
    orders.approve_void(request=request, disposition="not_made", actor=manager)
    return Order.objects.get(pk=kitchen_order.pk)


@pytest.mark.django_db
def test_refunds_need_a_manager(api_client, cashier, owed_order):
    api_client.force_authenticate(user=cashier)
    body = {"method": "cash", "amount": "100", "reason": "Item voided"}
    assert api_client.post(refund_url(owed_order), body,
                           format="json").status_code == 403
    assert api_client.get(REFUNDS).status_code == 403


@pytest.mark.django_db
def test_a_manager_refunds_what_is_owed(api_client, manager, owed_order):
    api_client.force_authenticate(user=manager)
    response = api_client.post(
        refund_url(owed_order), {"method": "cash", "amount": "100", "reason": "Item voided"}, format="json"
    )
    assert response.status_code == 201
    body = response.json()
    assert body["refund"]["issued_by"] == "bm" and body["refund"]["amount"] == "100.00"
    assert body["order"]["refund_due"] == "0.00" and body["order"]["amount_refunded"] == "100.00"


@pytest.mark.django_db
def test_invalid_refunds_are_rejected(api_client, manager, owed_order):
    api_client.force_authenticate(user=manager)
    for bad in (
        # no reason
        {"method": "cash", "amount": "100"},
        # more than is owed
        {"method": "cash", "amount": "150", "reason": "x"},
        {"method": "cash", "amount": "0", "reason": "x"},
        {"method": "card", "amount": "100", "reason": "x",
            "reference": "R"},  # was not paid by card
        {"method": "bitcoin", "amount": "100", "reason": "x"},
    ):
        assert api_client.post(refund_url(owed_order),
                               bad, format="json").status_code == 400
    assert Order.objects.get(pk=owed_order.pk).amount_refunded == 0


@pytest.mark.django_db
def test_another_branchs_manager_cannot_refund(api_client, make_user, bole, owed_order):
    api_client.force_authenticate(
        user=make_user("bm2", "Branch Manager", bole))
    body = {"method": "cash", "amount": "100", "reason": "Item voided"}
    assert api_client.post(refund_url(owed_order), body,
                           format="json").status_code == 404


@pytest.mark.django_db
def test_the_manager_reviews_refunds_with_validated_filters(api_client, manager, owed_order):
    services.issue_refund(order=owed_order, method="cash",
                          amount="40", reason="Part", actor=manager)
    api_client.force_authenticate(user=manager)
    body = api_client.get(REFUNDS).json()
    assert len(body["results"]) == 1 and "next" in body
    assert body["results"][0]["reason"] == "Part"
    assert len(api_client.get(
        f"{REFUNDS}?order={owed_order.public_id}").json()["results"]) == 1
    assert api_client.get(f"{REFUNDS}?order=nope").status_code == 400
