import pytest

from apps.audit import services as audit
from apps.tenancy.models import Organization

AUDIT = "/api/v1/audit/"
MINE = {"main", "bole", "org-wide", "rival"}


@pytest.fixture
def entries(org, main, bole, make_user):
    rival = Organization.objects.create(name="Rival", slug="rival")
    actor = make_user("actor", "Waiter", main)
    audit.record(action="branch.updated", organization=org,
                 branch=main, actor=actor, summary="main")
    audit.record(action="branch.updated", organization=org,
                 branch=bole, summary="bole")
    audit.record(action="payment_policy.changed",
                 organization=org, summary="org-wide")
    audit.record(action="branch.updated", organization=rival, summary="rival")


def seen(response):
    # make_user also writes role entries; look only at the ones this test created.
    return {row["summary"] for row in response.json()["results"]} & MINE


@pytest.mark.django_db
def test_the_log_is_for_reviewers_only(api_client, make_user, main):
    assert api_client.get(AUDIT).status_code == 401
    for name, role in (("waiter", "Waiter"), ("chef", "Chef"), ("cashier", "Cashier")):
        api_client.force_authenticate(user=make_user(name, role, main))
        assert api_client.get(AUDIT).status_code == 403


@pytest.mark.django_db
def test_the_owner_sees_the_whole_organization_and_nothing_of_a_rival(api_client, make_user, entries):
    api_client.force_authenticate(user=make_user("owner", "Owner"))
    response = api_client.get(AUDIT)
    assert seen(response) == {"main", "bole", "org-wide"}
    assert "next" in response.json()  # cursor pagination


@pytest.mark.django_db
def test_a_branch_manager_sees_only_their_branch(api_client, make_user, main, entries):
    api_client.force_authenticate(user=make_user("bm", "Branch Manager", main))
    assert seen(api_client.get(AUDIT)) == {"main"}


@pytest.mark.django_db
def test_filters_narrow_the_log_and_bad_input_is_rejected(api_client, make_user, bole, entries):
    api_client.force_authenticate(user=make_user("owner", "Owner"))
    assert seen(api_client.get(f"{AUDIT}?branch={bole.public_id}")) == {"bole"}
    assert seen(api_client.get(f"{AUDIT}?action=payment_policy.changed")) == {
        "org-wide"}
    assert seen(api_client.get(f"{AUDIT}?actor=actor")) == {"main"}
    assert api_client.get(f"{AUDIT}?branch=nope").status_code == 400
