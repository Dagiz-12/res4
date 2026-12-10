from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.models import AuditEntry
from apps.staff import services
from apps.staff.models import TimeEntry
from apps.tenancy.business_day import business_date
from apps.tenancy.models import Organization

from .helpers import add_shift, shift


def open_entry(user, branch, hours_ago):
    start = timezone.now() - timedelta(hours=hours_ago)
    return TimeEntry.objects.create(
        user=user, branch=branch, clock_in_at=start, business_date=business_date(
            branch, start),
        source="clock", created_by=user,
    )


# ---------- clocking ----------

@pytest.mark.django_db
def test_clocking_in_and_out_uses_the_servers_clock(waiter, main):
    entry = services.clock_in(user=waiter, branch=main)
    assert entry.clock_out_at is None and entry.source == "clock" and entry.created_by == waiter
    assert entry.business_date == business_date(main)
    done = services.clock_out(user=waiter)
    assert done.pk == entry.pk and done.clock_out_at > done.clock_in_at


@pytest.mark.django_db
def test_a_double_clock_in_is_refused_by_the_code_and_by_the_database(waiter, main):
    services.clock_in(user=waiter, branch=main)
    with pytest.raises(ValidationError):
        services.clock_in(user=waiter, branch=main)
    with pytest.raises(IntegrityError), transaction.atomic():
        TimeEntry.objects.create(
            user=waiter, branch=main, clock_in_at=timezone.now(), business_date=business_date(main),
            source="clock", created_by=waiter,
        )


@pytest.mark.django_db
def test_clock_out_needs_an_open_entry_and_a_sane_duration(waiter, main):
    with pytest.raises(ValidationError):
        services.clock_out(user=waiter)
    open_entry(waiter, main, hours_ago=20)  # a forgotten clock-out
    with pytest.raises(ValidationError):
        # past 16 hours the employee cannot simply close it
        services.clock_out(user=waiter)


@pytest.mark.django_db
def test_only_active_people_at_active_branches_of_their_own_organization_can_clock_in(
    waiter, main, bole
):
    rival_branch = Organization.objects.create(name="Rival", slug="rival").branches.create(
        name="X", code="X"
    )
    with pytest.raises(ValidationError):
        services.clock_in(user=waiter, branch=rival_branch)
    bole.is_active = False
    bole.save()
    with pytest.raises(ValidationError):
        services.clock_in(user=waiter, branch=bole)
    waiter.is_active = False
    waiter.save()
    with pytest.raises(ValidationError):
        services.clock_in(user=waiter, branch=main)
    assert TimeEntry.objects.count() == 0


# ---------- manual entries ----------

@pytest.mark.django_db
def test_a_manager_adds_forgotten_hours_and_it_is_recorded(waiter, main, manager):
    entry = add_shift(waiter, main, manager)
    start, end = shift(3)
    assert (entry.source, entry.created_by, entry.edited) == (
        "manual", manager, False)
    assert entry.business_date == start.date() and entry.note == "Forgot to clock"
    log = AuditEntry.objects.get(action="time_entry.added")
    assert log.actor == manager and log.after["reason"] == "Forgot to clock"
    assert services.minutes_worked(entry) == 480


@pytest.mark.django_db
def test_invalid_manual_entries_are_rejected(org, waiter, main, manager):
    start, end = shift(3)
    now = timezone.now()
    stranger = User.objects.create_user(
        username="stranger", password="x-Strong-pass-1",
        organization=Organization.objects.create(name="Rival", slug="rival"),
    )
    base = dict(user=waiter, branch=main, clock_in_at=start,
                clock_out_at=end, reason="Forgot", actor=manager)
    for bad in (
        {"reason": "  "},
        # nobody adds their own hours
        {"actor": waiter},
        {"actor": None},
        {"clock_out_at": start},
        {"clock_out_at": start - timedelta(hours=1)},
        # too long for one entry
        {"clock_out_at": start + timedelta(hours=17)},
        {"clock_in_at": now +
            timedelta(hours=1), "clock_out_at": now + timedelta(hours=3)},
        {"clock_in_at": start.replace(
            tzinfo=None), "clock_out_at": end.replace(tzinfo=None)},
        {"clock_out_at": None},
        {"user": stranger},
    ):
        with pytest.raises(ValidationError):
            services.add_entry(**{**base, **bad})
    assert TimeEntry.objects.count() == 0


@pytest.mark.django_db
def test_hours_cannot_overlap_but_may_touch(waiter, main, manager):
    add_shift(waiter, main, manager)
    start, end = shift(3)
    services.add_entry(  # starts the instant the last one ended: fine
        user=waiter, branch=main, clock_in_at=end, clock_out_at=end +
        timedelta(hours=2),
        reason="Stayed late", actor=manager,
    )
    with pytest.raises(ValidationError):
        services.add_entry(
            user=waiter, branch=main, clock_in_at=start + timedelta(hours=1),
            clock_out_at=start + timedelta(hours=2), reason="Overlaps", actor=manager,
        )
    # and the database refuses it as well
    with pytest.raises(IntegrityError), transaction.atomic():
        TimeEntry.objects.create(
            user=waiter, branch=main, clock_in_at=start + timedelta(hours=1),
            clock_out_at=start + timedelta(hours=2), business_date=start.date(),
            source="manual", created_by=manager,
        )


# ---------- corrections ----------

@pytest.mark.django_db
def test_a_manager_corrects_hours_and_the_change_is_audited(waiter, main, manager):
    entry = add_shift(waiter, main, manager)
    later = entry.clock_out_at + timedelta(hours=1)
    fixed = services.correct_entry(
        entry=entry, clock_out_at=later, reason="Stayed to close", actor=manager)
    assert fixed.clock_out_at == later and fixed.edited is True
    log = AuditEntry.objects.get(action="time_entry.corrected")
    assert log.actor == manager and set(log.before) == {"clock_out_at"}
    assert set(log.after) == {"clock_out_at", "reason"}
    with pytest.raises(ValidationError):
        services.correct_entry(entry=entry, clock_out_at=later,
                               reason="Again", actor=manager)  # nothing changes
    with pytest.raises(ValidationError):
        services.correct_entry(
            entry=entry, clock_out_at=later + timedelta(hours=1), reason="", actor=manager)


@pytest.mark.django_db
def test_a_forgotten_clock_out_is_closed_by_a_manager(waiter, main, manager):
    entry = open_entry(waiter, main, hours_ago=20)
    closed = services.correct_entry(
        entry=entry, clock_out_at=entry.clock_in_at + timedelta(hours=9), reason="Left at closing", actor=manager
    )
    assert closed.clock_out_at is not None
    services.clock_in(user=waiter, branch=main)  # free to work again


@pytest.mark.django_db
def test_nobody_edits_their_own_hours(waiter, main, manager, owner):
    # the owner records the manager's hours
    mine = add_shift(manager, main, owner)
    later = mine.clock_out_at + timedelta(hours=1)
    with pytest.raises(ValidationError):
        services.correct_entry(
            entry=mine, clock_out_at=later, reason="More", actor=manager)
    with pytest.raises(ValidationError):
        services.void_entry(entry=mine, reason="Remove", actor=manager)
    with pytest.raises(ValidationError):
        add_shift(manager, main, manager, days_ago=5)
    services.correct_entry(entry=mine, clock_out_at=later,
                           reason="Closing", actor=owner)  # someone else can


@pytest.mark.django_db
def test_voided_entries_stop_counting(waiter, main, manager):
    entry = add_shift(waiter, main, manager)
    with pytest.raises(ValidationError):
        services.void_entry(entry=entry, reason=" ", actor=manager)
    voided = services.void_entry(
        entry=entry, reason="Added by mistake", actor=manager)
    assert voided.voided_at is not None and voided.voided_by == manager
    with pytest.raises(ValidationError):
        services.void_entry(entry=entry, reason="Again", actor=manager)
    with pytest.raises(ValidationError):
        services.correct_entry(entry=entry, clock_out_at=entry.clock_out_at +
                               timedelta(hours=1), reason="x", actor=manager)
    # the same hours may now be entered
    assert add_shift(waiter, main, manager).pk != entry.pk

    stray = services.clock_in(user=waiter, branch=main)
    services.void_entry(
        entry=stray, reason="Tapped by accident", actor=manager)
    # a voided open entry no longer blocks clocking in
    services.clock_in(user=waiter, branch=main)
    assert AuditEntry.objects.filter(action="time_entry.voided").count() == 2


@pytest.mark.django_db
def test_clocking_out_in_the_same_instant_is_a_zero_minute_entry_not_an_error(waiter, main, monkeypatch):
    entry = services.clock_in(user=waiter, branch=main)
    # a clock that did not tick
    monkeypatch.setattr(services.timezone, "now", lambda: entry.clock_in_at)
    done = services.clock_out(user=waiter)
    assert done.clock_out_at > done.clock_in_at
    assert services.minutes_worked(done) == 0
