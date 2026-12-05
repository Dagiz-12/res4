import pytest
from django.core.exceptions import ValidationError

from apps.orders.policy import payment_mode, set_payment_policy


@pytest.mark.django_db
def test_defaults_follow_the_design(main):
    assert payment_mode(main, "qr") == "pay_first"
    assert payment_mode(main, "takeaway") == "pay_first"
    assert payment_mode(main, "waiter") == "pay_after"


@pytest.mark.django_db
def test_a_branch_can_override_one_channel_without_touching_the_others(main):
    set_payment_policy(branch=main, channel="waiter", mode="pay_first")
    main.refresh_from_db()
    assert payment_mode(main, "waiter") == "pay_first"
    assert payment_mode(main, "takeaway") == "pay_first"
    assert payment_mode(main, "qr") == "pay_first"


@pytest.mark.django_db
def test_bad_policy_values_are_rejected_or_ignored(main):
    with pytest.raises(ValidationError):
        set_payment_policy(
            branch=main, channel="drive_through", mode="pay_first")
    with pytest.raises(ValidationError):
        set_payment_policy(branch=main, channel="waiter", mode="whenever")
    main.settings = {"payment_policy": {"waiter": "nonsense"}}
    # unknown stored value: safe default
    assert payment_mode(main, "waiter") == "pay_after"
