import pytest

from .helpers import install_rules


@pytest.fixture
def owner(make_user):
    return make_user("owner", "Owner")


@pytest.fixture
def chain(make_user):
    return make_user("chain", "Chain Manager")


@pytest.fixture
def worker(make_user, main):
    return make_user("worker", "Waiter", main)


@pytest.fixture
def rules(org, owner):
    install_rules(org, owner)
