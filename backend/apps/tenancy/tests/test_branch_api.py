import pytest

from apps.accounts.permissions import requires
from apps.accounts.models import User
from apps.accounts.services import assign_role, seed_default_roles
from apps.tenancy.models import Branch, Organization

URL = "/api/v1/branches/"
PASSWORD = "x-Strong-pass-1"


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Demo Group", slug="demo")


@pytest.fixture
def roles(org):
    return seed_default_roles(org)


@pytest.fixture
def main(org):
    return Branch.objects.create(organization=org, name="Main", code="MAIN")


@pytest.fixture
def bole(org):
    return Branch.objects.create(organization=org, name="Bole", code="BOLE")


def make_user(org, name, role=None, branch=None):
    user = User.objects.create_user(
        username=name, password=PASSWORD, organization=org)
    if role:
        assign_role(user=user, role=role, branch=branch)
    return user


@pytest.fixture
def owner(org, roles, main, bole):
    return make_user(org, "owner", roles["Owner"])  # org-wide


@pytest.fixture
def waiter(org, roles, main, bole):
    return make_user(org, "waiter", roles["Waiter"], main)


def as_user(client, user):
    client.force_authenticate(user=user)
    return client


@pytest.mark.django_db
def test_branches_require_login(api_client):
    assert api_client.get(URL).status_code == 401


@pytest.mark.django_db
def test_owner_sees_every_branch(api_client, owner):
    names = {b["name"] for b in as_user(api_client, owner).get(URL).json()}
    assert names == {"Main", "Bole"}


@pytest.mark.django_db
def test_waiter_sees_only_their_own_branch(api_client, waiter):
    names = {b["name"] for b in as_user(api_client, waiter).get(URL).json()}
    assert names == {"Main"}


@pytest.mark.django_db
def test_user_with_no_roles_sees_nothing(api_client, org, main):
    nobody = make_user(org, "nobody")
    assert as_user(api_client, nobody).get(URL).json() == []


@pytest.mark.django_db
def test_other_branch_returns_404_not_403(api_client, waiter, bole):
    response = as_user(api_client, waiter).get(f"{URL}{bole.public_id}/")
    assert response.status_code == 404  # existence is not revealed


@pytest.mark.django_db
def test_another_organizations_branch_is_invisible(api_client, owner):
    rival = Organization.objects.create(name="Rival", slug="rival")
    foreign = Branch.objects.create(
        organization=rival, name="Foreign", code="FOR")
    client = as_user(api_client, owner)
    assert client.get(f"{URL}{foreign.public_id}/").status_code == 404
    assert "Foreign" not in str(client.get(URL).json())


@pytest.mark.django_db
def test_waiter_cannot_create_or_edit(api_client, waiter, main):
    client = as_user(api_client, waiter)
    assert client.post(URL, {"name": "X", "code": "X"},
                       format="json").status_code == 403
    assert client.patch(f"{URL}{main.public_id}/",
                        {"name": "Hacked"}, format="json").status_code == 403


@pytest.mark.django_db
def test_chain_manager_cannot_manage_branches(api_client, org, roles, main):
    chain = make_user(org, "chain", roles["Chain Manager"])  # lacks org.manage
    response = as_user(api_client, chain).post(
        URL, {"name": "X", "code": "X"}, format="json")
    assert response.status_code == 403


@pytest.mark.django_db
def test_org_manage_assigned_to_one_branch_is_not_enough(api_client, org, roles, main):
    # Owner role, but only at Main
    scoped_owner = make_user(org, "scoped", roles["Owner"], main)
    response = as_user(api_client, scoped_owner).post(
        URL, {"name": "X", "code": "X"}, format="json")
    assert response.status_code == 403


@pytest.mark.django_db
def test_owner_creates_a_branch_in_their_own_organization(api_client, owner, org):
    rival = Organization.objects.create(name="Rival", slug="rival")
    response = as_user(api_client, owner).post(
        URL,
        # attempted mass assignment
        {"name": "Piassa", "code": "pia", "organization": rival.id},
        format="json",
    )
    assert response.status_code == 201
    branch = Branch.objects.get(public_id=response.json()["public_id"])
    assert branch.organization == org
    assert branch.code == "PIA"  # normalised


@pytest.mark.django_db
def test_duplicate_code_is_rejected_case_insensitively(api_client, owner, main):
    response = as_user(api_client, owner).post(
        URL, {"name": "Copy", "code": "main"}, format="json")
    assert response.status_code == 400


@pytest.mark.django_db
def test_invalid_timezone_is_rejected(api_client, owner):
    response = as_user(api_client, owner).post(
        URL, {"name": "X", "code": "X", "timezone": "Mars/Olympus"}, format="json"
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_branches_cannot_be_deleted(api_client, owner, main):
    assert as_user(api_client, owner).delete(
        f"{URL}{main.public_id}/").status_code == 405


def test_requires_rejects_unknown_codenames():
    with pytest.raises(ValueError):
        requires("recipe.edti")
