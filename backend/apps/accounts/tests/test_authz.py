import pytest
from django.core.exceptions import ValidationError

from apps.accounts.authz import branches_for, can
from apps.accounts.models import Role, RolePermission, User
from apps.accounts.services import assign_role, revoke_role
from apps.tenancy.models import Branch, Organization


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Demo Group", slug="demo")


@pytest.fixture
def main(org):
    return Branch.objects.create(organization=org, name="Main", code="MAIN")


@pytest.fixture
def bole(org):
    return Branch.objects.create(organization=org, name="Bole", code="BOLE")


@pytest.fixture
def user(org):
    return User.objects.create_user(username="abel", password="x-Strong-pass-1", organization=org)


@pytest.fixture
def manager_role(org):
    role = Role.objects.create(organization=org, name="Branch Manager")
    RolePermission.objects.create(role=role, codename="cost.view")
    return role


@pytest.mark.django_db
def test_user_without_assignment_can_do_nothing(user, main):
    assert can(user, "cost.view", main) is False


@pytest.mark.django_db
def test_branch_assignment_applies_only_to_that_branch(user, manager_role, main, bole):
    assign_role(user=user, role=manager_role, branch=main)
    assert can(user, "cost.view", main) is True
    assert can(user, "cost.view", bole) is False
    assert can(user, "cost.view") is False  # org-level question
    assert can(user, "order.create", main) is False  # permission not in role


@pytest.mark.django_db
def test_org_wide_assignment_covers_every_branch(user, manager_role, main, bole):
    assign_role(user=user, role=manager_role, branch=None)
    assert can(user, "cost.view", main) is True
    assert can(user, "cost.view", bole) is True
    assert can(user, "cost.view") is True


@pytest.mark.django_db
def test_revoked_assignment_grants_nothing(user, manager_role, main):
    assignment = assign_role(user=user, role=manager_role, branch=main)
    revoke_role(assignment)
    assert can(user, "cost.view", main) is False


@pytest.mark.django_db
def test_org_wide_role_never_reaches_another_organizations_branch(user, manager_role):
    assign_role(user=user, role=manager_role, branch=None)
    other_org = Organization.objects.create(name="Rival", slug="rival")
    foreign_branch = Branch.objects.create(
        organization=other_org, name="X", code="X")
    assert can(user, "cost.view", foreign_branch) is False


@pytest.mark.django_db
def test_branches_for_lists_only_permitted_branches(user, manager_role, main, bole):
    assign_role(user=user, role=manager_role, branch=main)
    assert set(branches_for(user, "cost.view")) == {main}
    assign_role(user=user, role=manager_role, branch=None)
    assert set(branches_for(user, "cost.view")) == {main, bole}


@pytest.mark.django_db
def test_assign_role_rejects_cross_organization_branch(user, manager_role):
    other_org = Organization.objects.create(name="Rival", slug="rival")
    foreign_branch = Branch.objects.create(
        organization=other_org, name="X", code="X")
    with pytest.raises(ValidationError):
        assign_role(user=user, role=manager_role, branch=foreign_branch)
