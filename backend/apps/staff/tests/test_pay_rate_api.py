import json

import pytest

from apps.accounts.models import User
from apps.audit.models import AuditEntry
from apps.tenancy.models import Organization


def url(user):
    return f"/api/v1/staff/{user.public_id}/pay-rates/"


BODY = {"kind": "hourly", "amount": "73.25",
        "effective_from": "2026-01-01", "reason": "Hired"}


@pytest.mark.django_db
def test_pay_data_is_for_head_office_only(api_client, make_user, waiter, main):
    assert api_client.get(url(waiter)).status_code == 401
    for name, role in (("bm", "Branch Manager"), ("w2", "Waiter"), ("c1", "Chef")):
        api_client.force_authenticate(user=make_user(name, role, main))
        assert api_client.get(url(waiter)).status_code == 403
        assert api_client.post(
            url(waiter), BODY, format="json").status_code == 403


@pytest.mark.django_db
def test_the_chain_manager_sets_and_reads_pay_with_money_as_strings(api_client, make_user, waiter):
    api_client.force_authenticate(user=make_user("chain", "Chain Manager"))
    created = api_client.post(url(waiter), BODY, format="json")
    assert created.status_code == 201
    assert (created.json()["amount"], created.json()["kind"], created.json()[
            "set_by"]) == ("73.25", "hourly", "chain")
    api_client.post(url(waiter), {
                    **BODY, "amount": "80", "effective_from": "2026-07-01", "reason": "Raise"}, format="json")
    history = api_client.get(url(waiter)).json()
    assert [(row["amount"], row["effective_from"]) for row in history] == [
        ("80.00", "2026-07-01"), ("73.25", "2026-01-01"),
    ]


@pytest.mark.django_db
def test_an_auditor_can_read_pay_but_not_change_it(api_client, make_user, waiter, owner):
    api_client.force_authenticate(user=owner)
    api_client.post(url(waiter), BODY, format="json")
    api_client.force_authenticate(user=make_user("aud", "Auditor"))
    assert api_client.get(url(waiter)).status_code == 200
    assert api_client.post(url(waiter), BODY, format="json").status_code == 403


@pytest.mark.django_db
def test_reading_pay_is_itself_audited_and_amounts_never_reach_the_log(api_client, owner, waiter):
    api_client.force_authenticate(user=owner)
    api_client.post(url(waiter), BODY, format="json")
    api_client.get(url(waiter))
    assert AuditEntry.objects.filter(
        action="pay_rates.viewed", actor=owner).count() == 1
    log = json.dumps(api_client.get("/api/v1/audit/").json(), default=str)
    assert "pay_rate.set" in log and "pay_rates.viewed" in log
    assert "73.25" not in log


@pytest.mark.django_db
def test_invalid_pay_and_foreign_staff_are_rejected(api_client, owner, waiter):
    api_client.force_authenticate(user=owner)
    for bad in (
        {**BODY, "amount": "-1"}, {**BODY,
                                   "amount": "10.555"}, {**BODY, "kind": "daily"},
        {**BODY, "reason": ""}, {**BODY, "effective_from": "soon"},
    ):
        assert api_client.post(
            url(waiter), bad, format="json").status_code == 400
    # not even for yourself
    assert api_client.post(url(owner), BODY, format="json").status_code == 400

    stranger = User.objects.create_user(
        username="stranger", password="x-Strong-pass-1",
        organization=Organization.objects.create(name="Rival", slug="rival"),
    )
    assert api_client.get(url(stranger)).status_code == 404
    assert api_client.post(url(stranger), BODY,
                           format="json").status_code == 404
