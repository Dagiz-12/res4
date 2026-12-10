from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit import services as audit
from apps.core.money import quantize_money
from apps.tenancy.business_day import business_date

from .models import PayKind, PayRate, Timesheet, TimeEntry, TimeSource

MAX_ENTRY = timedelta(hours=16)
FUTURE_TOLERANCE = timedelta(minutes=5)  # clocks drift a little
MAX_TIMESHEET_DAYS = 92
OVERLAP = "These hours overlap another time entry for the same person."


def _short(text, limit, label):
    text = (text or "").strip()
    if len(text) > limit:
        raise ValidationError(f"{label} is limited to {limit} characters.")
    return text


def _reason(text):
    text = _short(text, 255, "The reason")
    if not text:
        raise ValidationError("A reason is required.")
    return text


def _same_organization(user, branch):
    if user.organization_id != branch.organization_id:
        raise ValidationError(
            "This person does not work for this organization.")


def _not_self(actor, user, verb):
    if actor is None:
        raise ValidationError("This must be done by a person.")
    if actor.pk == user.pk:
        raise ValidationError(
            f"You cannot {verb} your own hours. Ask another manager.")


def _check_interval(clock_in_at, clock_out_at, now):
    for name, value in (("clock-in", clock_in_at), ("clock-out", clock_out_at)):
        if value is None:
            continue
        if timezone.is_naive(value):
            raise ValidationError(
                f"The {name} time needs a time zone, for example 2026-12-05T08:00:00+03:00.")
        if value > now + FUTURE_TOLERANCE:
            raise ValidationError(f"The {name} time is in the future.")
    if clock_out_at is not None:
        if clock_out_at <= clock_in_at:
            raise ValidationError("Clock-out must be after clock-in.")
        if clock_out_at - clock_in_at > MAX_ENTRY:
            raise ValidationError(
                "A single entry cannot be longer than 16 hours. Split it in two.")


def minutes_worked(entry):
    return int((entry.clock_out_at - entry.clock_in_at).total_seconds() // 60)


# ---------- clocking ----------

@transaction.atomic
def clock_in(*, user, branch):
    if not user.is_active:
        raise ValidationError("This account is not active.")
    if not branch.is_active:
        raise ValidationError("This branch is not active.")
    _same_organization(user, branch)
    message = "You are already clocked in. Clock out first."
    if TimeEntry.objects.filter(user=user, clock_out_at__isnull=True, voided_at__isnull=True).exists():
        raise ValidationError(message)
    now = timezone.now()
    try:
        with transaction.atomic():  # a savepoint: a lost race must not poison the outer transaction
            return TimeEntry.objects.create(
                user=user, branch=branch, clock_in_at=now, business_date=business_date(
                    branch, now),
                source=TimeSource.CLOCK, created_by=user,
            )
    except IntegrityError:  # a double tap: the database let only one through
        raise ValidationError(message)


@transaction.atomic
def clock_out(*, user):
    entry = (
        TimeEntry.objects.select_for_update(of=("self",))
        .filter(user=user, clock_out_at__isnull=True, voided_at__isnull=True)
        .first()
    )
    if entry is None:
        raise ValidationError("You are not clocked in.")
    now = max(timezone.now(), entry.clock_in_at + timedelta(microseconds=1))
    if now - entry.clock_in_at > MAX_ENTRY:
        raise ValidationError(
            "You have been clocked in for more than 16 hours. Ask a manager to correct your hours."
        )
    if now <= entry.clock_in_at:
        now = entry.clock_in_at + timedelta(microseconds=1)
    entry.clock_out_at = now
    entry.save(update_fields=["clock_out_at", "updated_at"])
    return entry


# ---------- corrections by a manager ----------

def _lock_entry(entry):
    return (
        TimeEntry.objects.select_for_update(of=("self",))
        .select_related("user", "branch")
        .get(pk=entry.pk)
    )


def _require_editable(entry):
    if entry.voided_at is not None:
        raise ValidationError("This entry was voided.")
    if entry.timesheet_id is not None:
        raise ValidationError(
            "These hours were already approved and can no longer be changed.")


@transaction.atomic
def add_entry(*, user, branch, clock_in_at, clock_out_at, reason, actor):
    """A manager records hours that were never clocked (a forgotten shift)."""
    _not_self(actor, user, "add to")
    _same_organization(user, branch)
    reason = _reason(reason)
    if clock_out_at is None:
        raise ValidationError(
            "A manually added entry needs both a start and an end.")
    _check_interval(clock_in_at, clock_out_at, timezone.now())
    try:
        with transaction.atomic():
            entry = TimeEntry.objects.create(
                user=user, branch=branch, clock_in_at=clock_in_at, clock_out_at=clock_out_at,
                business_date=business_date(branch, clock_in_at), source=TimeSource.MANUAL,
                note=reason, created_by=actor,
            )
    except IntegrityError:
        raise ValidationError(OVERLAP)
    audit.record(
        action="time_entry.added", actor=actor, branch=branch, obj=entry,
        summary=f"Hours added for {user.username}",
        after={"clock_in_at": clock_in_at,
               "clock_out_at": clock_out_at, "reason": reason},
    )
    return entry


@transaction.atomic
def correct_entry(*, entry, reason, actor, clock_in_at=None, clock_out_at=None):
    """Change the times of an entry. Setting clock_out_at on an open entry closes it."""
    entry = _lock_entry(entry)
    _not_self(actor, entry.user, "change")
    reason = _reason(reason)
    _require_editable(entry)
    new_in = clock_in_at or entry.clock_in_at
    new_out = clock_out_at or entry.clock_out_at
    before = {"clock_in_at": entry.clock_in_at,
              "clock_out_at": entry.clock_out_at}
    after = {"clock_in_at": new_in, "clock_out_at": new_out}
    changes = audit.diff(before, after)
    if changes is None:
        raise ValidationError("Nothing would change.")
    _check_interval(new_in, new_out, timezone.now())

    entry.clock_in_at, entry.clock_out_at = new_in, new_out
    entry.business_date = business_date(entry.branch, new_in)
    entry.edited = True
    try:
        with transaction.atomic():
            entry.save(update_fields=[
                       "clock_in_at", "clock_out_at", "business_date", "edited", "updated_at"])
    except IntegrityError:
        raise ValidationError(OVERLAP)
    audit.record(
        action="time_entry.corrected", actor=actor, branch=entry.branch, obj=entry,
        summary=f"Hours of {entry.user.username} corrected",
        before=changes[0], after={**changes[1], "reason": reason},
    )
    return entry


@transaction.atomic
def void_entry(*, entry, reason, actor):
    entry = _lock_entry(entry)
    _not_self(actor, entry.user, "void")
    reason = _reason(reason)
    _require_editable(entry)
    entry.voided_at = timezone.now()
    entry.voided_by = actor
    entry.void_reason = reason
    entry.save(update_fields=["voided_at",
               "voided_by", "void_reason", "updated_at"])
    audit.record(
        action="time_entry.voided", actor=actor, branch=entry.branch, obj=entry,
        summary=f"Hours of {entry.user.username} voided",
        before={"clock_in_at": entry.clock_in_at,
                "clock_out_at": entry.clock_out_at},
        after={"reason": reason},
    )
    return entry


# ---------- approving hours ----------

@transaction.atomic
def approve_timesheet(*, user, branch, start_date, end_date, actor):
    """Lock one person's hours at one branch for a finished period."""
    _not_self(actor, user, "approve")
    _same_organization(user, branch)
    if end_date < start_date:
        raise ValidationError(
            "The end date must not be before the start date.")
    if (end_date - start_date).days >= MAX_TIMESHEET_DAYS:
        raise ValidationError("A timesheet can cover at most 92 days.")
    if end_date >= business_date(branch):
        raise ValidationError(
            "That period is not over yet. Approve it once the last day has finished.")

    live = TimeEntry.objects.filter(
        user=user, branch=branch, voided_at__isnull=True,
        business_date__gte=start_date, business_date__lte=end_date,
    )
    if live.filter(clock_out_at__isnull=True).exists():
        raise ValidationError(
            "There is still an open clock-in in this period. Close it first.")
    # Locked rows: a second approval for the same hours waits here, then finds nothing left.
    entries = list(live.filter(timesheet__isnull=True).select_for_update(
        of=("self",)).order_by("id"))
    if not entries:
        raise ValidationError("There are no unapproved hours in this period.")

    total = sum(minutes_worked(entry) for entry in entries)
    now = timezone.now()
    sheet = Timesheet.objects.create(
        user=user, branch=branch, start_date=start_date, end_date=end_date,
        entries_count=len(entries), total_minutes=total, approved_by=actor, approved_at=now,
    )
    TimeEntry.objects.filter(pk__in=[entry.pk for entry in entries]).update(
        timesheet=sheet, updated_at=now)
    audit.record(
        action="timesheet.approved", actor=actor, branch=branch, obj=sheet,
        summary=f"Hours of {user.username} approved ({start_date} to {end_date})",
        after={
            "person": user.username, "entries": len(entries),
            "hours": (Decimal(total) / 60).quantize(Decimal("0.01"), ROUND_HALF_UP),
        },
    )
    return sheet


# ---------- pay rates ----------

def current_rate(user, on_date):
    return (
        PayRate.objects.filter(user=user, effective_from__lte=on_date)
        .order_by("-effective_from", "-id")
        .first()
    )


@transaction.atomic
def set_pay_rate(*, user, kind, amount, effective_from, reason, actor, overtime_eligible=False):
    if actor is None:
        raise ValidationError("This must be done by a person.")
    if actor.pk == user.pk:
        raise ValidationError("You cannot set your own pay.")
    if actor.organization_id is None or actor.organization_id != user.organization_id:
        raise ValidationError(
            "This person does not work for your organization.")
    try:
        kind = PayKind(kind)
    except ValueError:
        raise ValidationError("Unknown pay type.")
    amount = Decimal(amount)
    if quantize_money(amount) != amount:
        raise ValidationError("The amount allows at most 2 decimal places.")
    if amount < 0:
        raise ValidationError("A pay rate cannot be negative.")
    reason = _reason(reason)

    rate = PayRate.objects.create(
        user=user, kind=kind, amount=amount, effective_from=effective_from, reason=reason,
        set_by=actor, overtime_eligible=bool(overtime_eligible),
    )
    # Note what is NOT here: the amount. Branch managers read the audit log, and
    # they must never learn anyone's pay from it.
    audit.record(
        action="pay_rate.set", actor=actor, organization=user.organization, obj=user,
        summary=f"Pay rate set for {user.username}, effective {effective_from}",
        after={"kind": kind.value,
               "effective_from": effective_from, "reason": reason, "overtime_eligible": bool(overtime_eligible)},
    )
    return rate
