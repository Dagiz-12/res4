import pytest

from apps.accounts.authz import can
from apps.accounts.catalog import PERMISSIONS
from apps.accounts.defaults import DEFAULT_ROLES
from apps.accounts.models import Role, RolePermission, User
from apps.accounts.services import assign_role, seed_default_roles
from apps.tenancy.models import Branch, Organization


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Demo Group", slug="demo")


def roles_with(codename):
    return set(
        RolePermission.objects.filter(
            codename=codename).values_list("role__name", flat=True)
    )


def test_every_default_permission_exists_in_the_catalog():
    for name, spec in DEFAULT_ROLES.items():
        unknown = set(spec["permissions"]) - set(PERMISSIONS)
        assert not unknown, f"{name} lists unknown permissions: {unknown}"


@pytest.mark.django_db
def test_seeding_is_idempotent(org):
    seed_default_roles(org)
    first = RolePermission.objects.count()
    seed_default_roles(org)
    assert Role.objects.filter(organization=org).count() == len(DEFAULT_ROLES)
    assert RolePermission.objects.count() == first


@pytest.mark.django_db
def test_owner_holds_every_permission(org):
    seed_default_roles(org)
    owner = Role.objects.get(organization=org, name="Owner")
    assert set(owner.permissions.values_list(
        "codename", flat=True)) == set(PERMISSIONS)


@pytest.mark.django_db
def test_only_managers_above_the_branch_can_edit_recipes(org):
    seed_default_roles(org)
    assert roles_with("recipe.edit") == {"Owner", "Chain Manager"}


@pytest.mark.django_db
def test_payroll_access_is_restricted(org):
    seed_default_roles(org)
    assert roles_with("payroll.manage") == {"Owner", "Chain Manager"}
    assert roles_with("payroll.view") == {"Owner", "Chain Manager", "Auditor"}


@pytest.mark.django_db
def test_a_chef_can_work_the_kitchen_but_not_change_recipes(org):
    roles = seed_default_roles(org)
    branch = Branch.objects.create(organization=org, name="Main", code="MAIN")
    chef = User.objects.create_user(
        username="chef1", password="x-Strong-pass-1", organization=org)
    assign_role(user=chef, role=roles["Chef"], branch=branch)
    assert can(chef, "kitchen.update", branch) is True
    assert can(chef, "recipe.edit", branch) is False
