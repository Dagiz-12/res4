import pytest
from django.core.cache import cache
from rest_framework.test import APIClient


@pytest.fixture(autouse=True)
def _clear_cache():
    # Throttle counters live in the cache; don't let one test throttle the next.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def api_client():
    return APIClient()


PASSWORD = "x-Strong-pass-1"


@pytest.fixture
def org(db):
    from apps.tenancy.models import Organization
    return Organization.objects.create(name="Demo Group", slug="demo")


@pytest.fixture
def roles(org):
    from apps.accounts.services import seed_default_roles
    return seed_default_roles(org)


@pytest.fixture
def main(org):
    from apps.tenancy.models import Branch
    return Branch.objects.create(organization=org, name="Main", code="MAIN")


@pytest.fixture
def bole(org):
    from apps.tenancy.models import Branch
    return Branch.objects.create(organization=org, name="Bole", code="BOLE")


@pytest.fixture
def make_user(org, roles):
    from apps.accounts.models import User
    from apps.accounts.services import assign_role

    def _make(username, role_name, branch=None):
        user = User.objects.create_user(
            username=username, password=PASSWORD, organization=org)
        assign_role(user=user, role=roles[role_name], branch=branch)
        return user

    return _make
