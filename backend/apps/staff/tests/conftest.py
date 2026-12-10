import pytest


@pytest.fixture
def waiter(make_user, main):
    return make_user("waiter", "Waiter", main)


@pytest.fixture
def manager(make_user, main):
    return make_user("bm", "Branch Manager", main)


@pytest.fixture
def owner(make_user):
    return make_user("owner", "Owner")
