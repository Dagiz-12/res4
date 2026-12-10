import json
from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.models import User
from apps.audit.models import AuditEntry
from apps.core.models import AppendOnlyError
from apps.staff import services
from apps.tenancy.models import Organization


def rate(user, actor, amount="50", effective=date(2026, 1, 1), **kwargs):
    return services.set_pay_rate(
        user=user, kind=kwargs.pop("kind", "hourly"), amount=amount, effective_from=effective,
        reason=kwargs.pop("reason", "Hired"), actor=actor, **kwargs
    )


@pytest.mark.django_db
def test_the_current_rate_depends_on_the_date(waiter, owner):
    rate(waiter, owner, "50", date(2026, 1, 1))
    rate(waiter, owner, "60", date(2026, 6, 1), reason="Raise")
    assert services.current_rate(waiter, date(2025, 12, 31)) is None
    assert services.current_rate(waiter, date(
        2026, 3, 1)).amount == Decimal("50.00")
    assert services.current_rate(waiter, date(
        2026, 6, 1)).amount == Decimal("60.00")
    assert services.current_rate(waiter, date(
        2027, 1, 1)).amount == Decimal("60.00")


@pytest.mark.django_db
def test_a_correction_for_the_same_date_supersedes_without_erasing(waiter, owner):
    first = rate(waiter, owner, "50", date(2026, 1, 1))
    rate(waiter, owner, "55", date(2026, 1, 1), reason="Corrected a typo")
    assert services.current_rate(waiter, date(
        2026, 2, 1)).amount == Decimal("55.00")
    assert first.amount == Decimal("50.00")  # the old row is still there
    first.amount = Decimal("1")
    with pytest.raises(AppendOnlyError):
        first.save()


@pytest.mark.django_db
def test_invalid_pay_rates_are_rejected(waiter, owner):
    stranger = User.objects.create_user(
        username="stranger", password="x-Strong-pass-1",
        organization=Organization.objects.create(name="Rival", slug="rival"),
    )
    for bad in (
        {"amount": "-1"}, {"amount": "10.555"}, {"kind": "daily"}, {"reason": "  "},
        {"actor": waiter},                      # nobody sets their own pay
        {"actor": None},
        # not this organization's employee
        {"user": stranger},
    ):
        args = {"user": waiter, "actor": owner, **bad}
        with pytest.raises(ValidationError):
            rate(args.pop("user"), args.pop("actor"), **args)
    with pytest.raises(ValidationError):
        rate(owner, owner)  # not even the owner sets their own


@pytest.mark.django_db
def test_the_audit_log_records_that_pay_changed_but_never_how_much(waiter, owner):
    rate(waiter, owner, "73.25", date(2026, 1, 1))
    entry = AuditEntry.objects.get(action="pay_rate.set")
    visible = json.dumps(
        [entry.summary, entry.before, entry.after], default=str)
    assert "73" not in visible
    assert entry.actor == owner and entry.after["kind"] == "hourly"
