import uuid

import pytest

VOIDS = "/api/v1/void-requests/"


def request_url(order):
    return f"/api/v1/orders/{order.public_id}/void-requests/"


def first_line(order):
    return order.lines.order_by("id").first()


@pytest.fixture
def waiter(make_user, main):
    return make_user("waiter", "Waiter", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


@pytest.mark.django_db
def test_a_waiter_requests_a_void_and_it_appears_on_the_order(api_client, waiter, kitchen_order):
    api_client.force_authenticate(user=waiter)
    body = {"line": str(first_line(kitchen_order).public_id),
            "reason": "Wrong dish"}
    response = api_client.post(request_url(kitchen_order), body, format="json")
    assert response.status_code == 201
    data = response.json()
    assert data["total"] == "200.00"  # unchanged until a manager decides
    assert [(v["status"], v["reason"])
            for v in data["void_requests"]] == [("pending", "Wrong dish")]


@pytest.mark.django_db
def test_who_may_request_and_who_may_decide(api_client, make_user, main, kitchen_order):
    body = {"line": str(first_line(kitchen_order).public_id),
            "reason": "Wrong dish"}
    api_client.force_authenticate(user=make_user("chef", "Chef", main))
    assert api_client.post(request_url(kitchen_order),
                           body, format="json").status_code == 403
    api_client.force_authenticate(user=make_user("waiter", "Waiter", main))
    assert api_client.post(request_url(kitchen_order),
                           body, format="json").status_code == 201
    # waiters cannot see the approval queue
    assert api_client.get(VOIDS).status_code == 403


@pytest.mark.django_db
def test_bad_void_requests_are_rejected(api_client, waiter, kitchen_order):
    api_client.force_authenticate(user=waiter)
    line = str(first_line(kitchen_order).public_id)
    assert api_client.post(request_url(kitchen_order), {
                           "line": line, "reason": ""}, format="json").status_code == 400
    assert api_client.post(request_url(kitchen_order), {
                           "line": "nope", "reason": "x"}, format="json").status_code == 400
    assert api_client.post(
        request_url(kitchen_order), {"line": str(uuid.uuid4()), "reason": "x"}, format="json"
    ).status_code == 404


@pytest.mark.django_db
def test_the_manager_works_through_the_queue(api_client, waiter, manager, kitchen_order):
    from apps.orders import services

    services.request_void(
        order=kitchen_order, line=first_line(kitchen_order), reason="Wrong dish", actor=waiter
    )
    api_client.force_authenticate(user=manager)
    queue = api_client.get(f"{VOIDS}?status=pending").json()["results"]
    assert len(queue) == 1
    assert (queue[0]["item_name"], queue[0]
            ["requested_by"]) == ("Pizza", "waiter")

    url = f"{VOIDS}{queue[0]['public_id']}/approve/"
    assert api_client.post(
        url, {"disposition": "maybe"}, format="json").status_code == 400
    approved = api_client.post(
        url, {"disposition": "not_made", "note": "Not started"}, format="json")
    assert approved.status_code == 200 and approved.json()[
        "status"] == "approved"

    order = api_client.get(f"/api/v1/orders/{kitchen_order.public_id}/").json()
    assert order["total"] == "100.00"
    assert [line["is_voided"] for line in order["lines"]] == [True, False]
    assert api_client.post(
        url, {"disposition": "not_made"}, format="json").status_code == 400
    assert api_client.get(f"{VOIDS}?status=bogus").status_code == 400


@pytest.mark.django_db
def test_a_manager_can_reject(api_client, waiter, manager, kitchen_order):
    from apps.orders import services

    pending = services.request_void(
        order=kitchen_order, line=first_line(kitchen_order), reason="Wrong dish", actor=waiter
    )
    api_client.force_authenticate(user=manager)
    rejected = api_client.post(
        f"{VOIDS}{pending.public_id}/reject/", {"note": "Fine as cooked"}, format="json")
    assert rejected.status_code == 200 and rejected.json()[
        "status"] == "rejected"
    order = api_client.get(f"/api/v1/orders/{kitchen_order.public_id}/").json()
    assert order["total"] == "200.00"


@pytest.mark.django_db
def test_another_branchs_manager_cannot_see_or_decide(
    api_client, make_user, bole, waiter, kitchen_order
):
    from apps.orders import services

    pending = services.request_void(
        order=kitchen_order, line=first_line(kitchen_order), reason="Wrong dish", actor=waiter
    )
    api_client.force_authenticate(
        user=make_user("bm2", "Branch Manager", bole))
    assert api_client.get(VOIDS).json()["results"] == []
    url = f"{VOIDS}{pending.public_id}/approve/"
    assert api_client.post(
        url, {"disposition": "not_made"}, format="json").status_code == 404
