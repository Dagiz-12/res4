from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeBoundary, RangeOperators
from django.db import models
from django.db.models import F, Func, Q

from apps.core.models import AppendOnlyModel, BaseModel, PublicIDModel
from apps.core.money import MoneyField


class TsTzRange(Func):
    """SQL TSTZRANGE(start, end, '[)'): an open end (a clock-in with no clock-out yet)
    means 'until further notice', which is exactly what an open entry is."""

    function = "TSTZRANGE"
    output_field = DateTimeRangeField()


class TimeSource(models.TextChoices):
    CLOCK = "clock", "Clocked by the employee"
    MANUAL = "manual", "Entered by a manager"


class Timesheet(BaseModel):
    """An approved set of hours for one person at one branch."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL,
                             on_delete=models.PROTECT, related_name="timesheets")
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="timesheets")
    start_date = models.DateField()
    end_date = models.DateField()
    entries_count = models.PositiveIntegerField()
    total_minutes = models.PositiveIntegerField()
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(
            fields=["branch", "start_date"], name="timesheet_branch_start")]
        constraints = [
            models.CheckConstraint(condition=Q(start_date__lte=F(
                "end_date")), name="timesheet_dates_ordered"),
        ]


class TimeEntry(BaseModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="time_entries")
    branch = models.ForeignKey(
        "tenancy.Branch", on_delete=models.PROTECT, related_name="time_entries")
    clock_in_at = models.DateTimeField()
    # NULL while the person is still working
    clock_out_at = models.DateTimeField(null=True, blank=True)
    business_date = models.DateField()  # the trading day the shift started on
    source = models.CharField(max_length=10, choices=TimeSource.choices)
    # a manager changed the times after the fact
    edited = models.BooleanField(default=False)
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    timesheet = models.ForeignKey(
        Timesheet, null=True, blank=True, on_delete=models.PROTECT, related_name="entries"
    )  # set when the hours are approved: the entry is locked from then on
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    void_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["branch", "business_date"],
                         name="timeentry_branch_day"),
            models.Index(fields=["user", "clock_in_at"],
                         name="timeentry_user_time"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(clock_out_at__isnull=True) | Q(
                    clock_out_at__gt=F("clock_in_at")),
                name="timeentry_out_after_in",
            ),
            models.UniqueConstraint(
                fields=["user"], condition=Q(clock_out_at__isnull=True, voided_at__isnull=True),
                name="one_open_entry_per_user",
            ),
            # No person can have two live entries whose time ranges overlap. [) ranges let
            # one shift end at the exact moment the next begins.
            ExclusionConstraint(
                name="no_overlapping_time_entries",
                expressions=[
                    (TsTzRange("clock_in_at", "clock_out_at",
                     RangeBoundary()), RangeOperators.OVERLAPS),
                    ("user", RangeOperators.EQUAL),
                ],
                condition=Q(voided_at__isnull=True),
            ),
            models.CheckConstraint(
                condition=Q(timesheet__isnull=True) | Q(
                    clock_out_at__isnull=False),
                name="locked_entries_are_closed",
            ),
            models.CheckConstraint(
                condition=(
                    Q(voided_at__isnull=True, voided_by__isnull=True)
                    | Q(voided_at__isnull=False, voided_by__isnull=False)
                ),
                name="timeentry_void_is_complete",
            ),
        ]


class PayKind(models.TextChoices):
    HOURLY = "hourly", "Per hour"
    MONTHLY = "monthly", "Per month"


class PayRate(PublicIDModel, AppendOnlyModel):
    """What a person is paid. A new row for every change; today's rate is the newest
    row whose effective_from has arrived. Deliberately NOT registered in the admin."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL,
                             on_delete=models.PROTECT, related_name="pay_rates")
    kind = models.CharField(max_length=10, choices=PayKind.choices)
    amount = MoneyField()  # per hour, or per month
    overtime_eligible = models.BooleanField(default=False)
    effective_from = models.DateField()
    reason = models.CharField(max_length=255)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(
            fields=["user", "-effective_from", "-id"], name="payrate_user_effective")]
        constraints = [
            models.CheckConstraint(condition=Q(
                amount__gte=0), name="payrate_non_negative"),
            models.CheckConstraint(condition=~Q(
                reason=""), name="payrate_has_reason"),
        ]
