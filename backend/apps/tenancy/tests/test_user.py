import pytest

from apps.accounts.models import User


@pytest.mark.django_db
def test_many_users_can_have_no_email():
    User.objects.create_user(
        username="waiter1", password="x-Strong-pass-1", email="")
    User.objects.create_user(
        username="waiter2", password="x-Strong-pass-1", email="")
    assert User.objects.filter(email__isnull=True).count() == 2
