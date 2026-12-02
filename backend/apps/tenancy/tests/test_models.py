import pytest
from django.db import IntegrityError, transaction

from apps.tenancy.models import Branch, Organization


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Demo Group", slug="demo")


@pytest.mark.django_db
def test_branch_code_is_unique_within_an_organization(org):
    Branch.objects.create(organization=org, name="Main", code="MAIN")
    with pytest.raises(IntegrityError), transaction.atomic():
        Branch.objects.create(organization=org, name="Other", code="MAIN")


@pytest.mark.django_db
def test_same_branch_code_allowed_in_different_organizations(org):
    other = Organization.objects.create(name="Other Group", slug="other")
    Branch.objects.create(organization=org, name="Main", code="MAIN")
    Branch.objects.create(organization=other, name="Main", code="MAIN")
    assert Branch.objects.count() == 2
