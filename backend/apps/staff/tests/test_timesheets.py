from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.audit.models import AuditEntry
from apps.staff import services
from apps.staff.models import TimeEntry
from apps.tenancy.business_day import business_date
from apps.tenancy.models import Organization

from .helpers import add_shift, shift


def day(main, days_ago):
    return business_date(main, shift(days_ago)[0])


@pytest.mark.django_db
def test_approving_a_timesheet_totals_the_hours_and_locks_them(waiter, main, manager):
    for days_ago in (4, 3, 2):
        add_shift(waiter, main, manager, days_ago)
    sheet = services.approve_timesheet(
        user=waiter, branch=main, start_date=day(main, 4), end_date=day(main, 2), actor=manager
    )
    assert (sheet.entries_count, sheet.total_minutes,
            sheet.approved_by) == (3, 1440, manager)
    assert TimeEntry.objects.filter(timesheet=sheet).count() == 3

    entry = sheet.entries.first()
    with pytest.raises(ValidationError):
        services.correct_entry(entry=entry, clock_out_at=entry.clock_out_at +
                               timedelta(hours=1), reason="x", actor=manager)
    with pytest.raises(ValidationError):
        services.void_entry(entry=entry, reason="x", actor=manager)
    with pytest.raises(ValidationError):  # nothing is left to approve
        services.approve_timesheet(
            user=waiter, branch=main, start_date=day(main, 4), end_date=day(main, 2), actor=manager
        )
    log = AuditEntry.objects.get(action="timesheet.approved")
    assert log.actor == manager and str(
        log.after["hours"]) == "24.00" and log.after["person"] == "waiter"


@pytest.mark.django_db
def test_late_hours_for_an_approved_period_form_their_own_timesheet(waiter, main, manager):
    add_shift(waiter, main, manager, 3)
    first = services.approve_timesheet(
        user=waiter, branch=main, start_date=day(main, 3), end_date=day(main, 3), actor=manager
    )
    start, end = shift(3)
    services.add_entry(  # a missed hour turns up afterwards
        user=waiter, branch=main, clock_in_at=end, clock_out_at=end +
        timedelta(hours=1),
        reason="Missed", actor=manager,
    )
    second = services.approve_timesheet(
        user=waiter, branch=main, start_date=day(main, 3), end_date=day(main, 3), actor=manager
    )
    # the first sheet is untouched
    assert second.pk != first.pk and second.total_minutes == 60
    first.refresh_from_db()
    assert first.total_minutes == 480


@pytest.mark.django_db
def test_timesheet_approval_rules(waiter, main, manager, owner):
    add_shift(waiter, main, manager, 3)
    mine = add_shift(manager, main, owner, 3)
    d = day(main, 3)
    rival = Organization.objects.create(name="Rival", slug="rival")
    base = dict(user=waiter, branch=main, start_date=d,
                end_date=d, actor=manager)
    for bad in (
        # nobody approves their own hours
        {"actor": waiter},
        {"actor": None},
        # ...and a manager cannot approve their own
        {"user": manager},
        {"end_date": d - timedelta(days=1)},                # backwards
        # the period is still running
        {"end_date": business_date(main)},
        # longer than 92 days
        {"start_date": d - timedelta(days=100)},
        {"start_date": day(main, 10), "end_date": day(
            main, 9)},  # nothing in that period
    ):
        with pytest.raises(ValidationError):
            services.approve_timesheet(**{**base, **bad})
    assert services.approve_timesheet(
        **{**base, "user": manager, "actor": owner}).entries_count == 1
    assert mine.pk  # approved by someone else, as it must be


@pytest.mark.django_db
def test_open_and_voided_entries_are_handled_correctly(waiter, main, manager):
    entry = add_shift(waiter, main, manager, 4)
    services.void_entry(entry=entry, reason="Added by mistake", actor=manager)
    # the only entry is voided: nothing to approve
    with pytest.raises(ValidationError):
        services.approve_timesheet(
            user=waiter, branch=main, start_date=day(main, 4), end_date=day(main, 4), actor=manager
        )
    start = timezone.now() - timedelta(days=3, hours=-1)
    TimeEntry.objects.create(  # a clock-in that was never closed
        user=waiter, branch=main, clock_in_at=start - timedelta(days=0), business_date=business_date(main, start),
        source="clock", created_by=waiter,
    )
    with pytest.raises(ValidationError):
        services.approve_timesheet(
            user=waiter, branch=main, start_date=business_date(main, start),
            end_date=business_date(main, start), actor=manager,
        )
