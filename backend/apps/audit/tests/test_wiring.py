import json
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.models import User
from apps.accounts.services import assign_role, revoke_role
from apps.audit.models import AuditEntry
from apps.inventory import counts
from apps.orders.policy import set_payment_policy
from apps.waste import services as waste

PASSWORD = "x-Strong-pass-1"
LOGIN = "/api/v1/auth/login/"
REFRESH = "/api/v1/auth/refresh/"


def latest(action):
    return AuditEntry.objects.filter(action=action).order_by("-id").first()


@pytest.mark.django_db
def test_branch_changes_are_logged_with_request_details(api_client, make_user):
    owner = make_user("owner", "Owner")
    api_client.force_authenticate(user=owner)
    created = api_client.post(
        "/api/v1/branches/", {"name": "Piassa", "code": "pia"}, format="json")
    assert created.status_code == 201
    entry = latest("branch.created")
    assert entry.actor == owner and entry.after["code"] == "PIA"
    assert str(
        entry.request_id) == created["X-Request-ID"] and entry.ip == "127.0.0.1"

    url = f"/api/v1/branches/{created.json()['public_id']}/"
    assert api_client.patch(
        url, {"name": "Piassa Main"}, format="json").status_code == 200
    update = latest("branch.updated")
    assert (update.before, update.after) == (
        {"name": "Piassa"}, {"name": "Piassa Main"})

    count = AuditEntry.objects.count()
    api_client.patch(url, {"name": "Piassa Main"}, format="json")
    assert AuditEntry.objects.count() == count  # nothing changed, nothing logged


@pytest.mark.django_db
def test_price_changes_are_logged_with_before_and_after(api_client, make_user, menu):
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    url = f"/api/v1/menu-items/{menu.pizza.public_id}/"
    assert api_client.patch(
        url, {"base_price": "150"}, format="json").status_code == 200
    entry = latest("menu_item.updated")
    assert set(entry.before) == set(entry.after) == {
        "base_price"}  # only what changed
    assert Decimal(entry.before["base_price"]) == Decimal("100")
    assert Decimal(entry.after["base_price"]) == Decimal("150")
    assert entry.object_id == str(menu.pizza.public_id)


@pytest.mark.django_db
def test_role_changes_name_who_made_them(org, main, roles, make_user):
    owner = make_user("owner", "Owner")
    newcomer = User.objects.create_user(
        username="newbie", password=PASSWORD, organization=org)
    assignment = assign_role(
        user=newcomer, role=roles["Waiter"], branch=main, actor=owner)
    granted = latest("role.assigned")
    assert (granted.actor, granted.branch) == (owner, main)
    assert granted.object_id == str(newcomer.public_id)
    assert granted.after == {"role": "Waiter", "branch": "MAIN"}
    revoke_role(assignment, actor=owner)
    assert latest("role.revoked").before == {
        "role": "Waiter", "branch": "MAIN"}


@pytest.mark.django_db
def test_payment_policy_changes_are_logged_only_when_something_changes(main, make_user):
    owner = make_user("owner", "Owner")
    set_payment_policy(branch=main, channel="waiter",
                       mode="pay_first", actor=owner)
    entry = latest("payment_policy.changed")
    assert (entry.before, entry.after, entry.actor) == (
        {"waiter": "pay_after"}, {"waiter": "pay_first"}, owner,
    )
    count = AuditEntry.objects.count()
    set_payment_policy(branch=main, channel="waiter",
                       mode="pay_first", actor=owner)
    assert AuditEntry.objects.count() == count


@pytest.mark.django_db
def test_waste_reviews_are_logged_without_costs_and_failures_are_not(main, menu, make_user):
    chef = make_user("chef", "Chef", main)
    manager = make_user("bm", "Branch Manager", main)
    record = waste.record_waste(
        branch=main, ingredient=menu.flour, quantity=400, reason="spoilage", actor=chef
    )
    waste.review_waste(record=record, actor=manager, note="Checked")
    entry = latest("waste.reviewed")
    assert (entry.actor, entry.branch) == (manager, main)
    assert entry.after["review_note"] == "Checked"
    assert "cost" not in json.dumps(entry.after).lower()

    own = waste.record_waste(
        branch=main, ingredient=menu.flour, quantity=10, reason="spoilage", actor=manager
    )
    with pytest.raises(ValidationError):
        # refused: leaves no entry behind
        waste.review_waste(record=own, actor=manager)
    assert AuditEntry.objects.filter(action="waste.reviewed").count() == 1


@pytest.mark.django_db
def test_posting_and_cancelling_counts_are_logged(main, menu, make_user):
    keeper = make_user("keeper", "Storekeeper", main)
    manager = make_user("bm", "Branch Manager", main)
    count = counts.start_count(branch=main, actor=keeper)
    counts.record_count(count=count, ingredient=menu.flour,
                        quantity=9800, actor=keeper)
    counts.record_count(count=count, ingredient=menu.cheese,
                        quantity=10000, actor=keeper)
    counts.post_count(count=count, actor=manager)
    posted = latest("stock_count.posted")
    assert posted.actor == manager and posted.after == {
        "lines": 2, "corrections": 1}
    second = counts.start_count(branch=main, actor=keeper)
    counts.cancel_count(count=second, actor=manager)
    assert latest("stock_count.cancelled").actor == manager


@pytest.mark.django_db
def test_sign_ins_and_failures_are_logged_without_what_was_typed(api_client, org):
    user = User.objects.create_user(
        username="abel", password=PASSWORD, organization=org)
    api_client.post(LOGIN, {"username": "abel",
                    "password": PASSWORD}, format="json")
    assert latest("auth.login").actor == user

    api_client.post(LOGIN, {"username": "abel",
                    "password": "wrong"}, format="json")
    known = latest("auth.login_failed")
    assert known.actor is None and known.object_id == str(user.public_id)

    api_client.post(
        LOGIN, {"username": "hunter2-typed-by-mistake", "password": "x"}, format="json")
    unknown = latest("auth.login_failed")
    assert unknown.object_id == "" and unknown.organization is None
    assert "hunter2" not in json.dumps([unknown.summary, unknown.after])


@pytest.mark.django_db
def test_a_replayed_refresh_token_is_logged_as_a_security_event(api_client, org):
    user = User.objects.create_user(
        username="abel", password=PASSWORD, organization=org)
    first = api_client.post(
        LOGIN, {"username": "abel", "password": PASSWORD}, format="json")
    stolen = first.cookies["refresh_token"].value
    # the real owner rotates normally
    assert api_client.post(REFRESH).status_code == 200
    # an attacker replays the old token
    api_client.cookies["refresh_token"] = stolen
    assert api_client.post(REFRESH).status_code == 401
    entry = latest("auth.refresh_reuse_detected")
    assert entry.actor == user and entry.ip == "127.0.0.1"
