import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import Role, RoleAssignment, RolePermission, User
from apps.tenancy.models import Branch, Organization


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Demo Group", slug="demo")


@pytest.fixture
def branch(org):
    return Branch.objects.create(organization=org, name="Main", code="MAIN")


@pytest.fixture
def role(org):
    return Role.objects.create(organization=org, name="Waiter")


@pytest.fixture
def user(org):
    return User.objects.create_user(username="abel", password="x-Strong-pass-1", organization=org)


@pytest.mark.django_db
def test_unknown_permission_codename_is_rejected(role):
    with pytest.raises(ValidationError):
        RolePermission(role=role, codename="make.coffee").full_clean(
            exclude=["role"])


@pytest.mark.django_db
def test_cannot_hold_same_role_twice_at_same_branch(user, role, branch):
    RoleAssignment.objects.create(user=user, role=role, branch=branch)
    with pytest.raises(IntegrityError), transaction.atomic():
        RoleAssignment.objects.create(user=user, role=role, branch=branch)


@pytest.mark.django_db
def test_cannot_hold_same_role_org_wide_twice(user, role):
    RoleAssignment.objects.create(user=user, role=role, branch=None)
    with pytest.raises(IntegrityError), transaction.atomic():
        RoleAssignment.objects.create(user=user, role=role, branch=None)


@pytest.mark.django_db
def test_role_can_be_regranted_after_revocation(user, role, branch):
    first = RoleAssignment.objects.create(user=user, role=role, branch=branch)
    first.revoked_at = timezone.now()
    first.save()
    RoleAssignment.objects.create(user=user, role=role, branch=branch)
    assert RoleAssignment.objects.filter(user=user).count() == 2
