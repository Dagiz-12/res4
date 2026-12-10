import calendar
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.utils import timezone

from apps.payroll import services as payroll
from apps.staff import services as staff

# Round numbers chosen so the arithmetic can be checked by hand. They are NOT any country's law.
TEST_RULES = {
    "overtime": {
        "monthly_hours_divisor": "200",
        "bands": [
            {"after_hours": "8", "multiplier": "1.5"},
            {"after_hours": "10", "multiplier": "2"},
        ],
    },
    "income_tax": {
        "brackets": [
            {"up_to": "1000", "rate": "0"},
            {"up_to": "3000", "rate": "0.10"},
            {"up_to": None, "rate": "0.20"},
        ],
        "pension_deductible": True,
    },
    "pension": {"employee_rate": "0.07", "employer_rate": "0.11", "base": "base_pay"},
}


def install_rules(org, actor, effective=date(2020, 1, 1)):
    for kind, body in TEST_RULES.items():
        payroll.set_rules(
            organization=org, kind=kind, effective_from=effective, rules=body,
            note="Test numbers, not law", actor=actor,
        )


def target_month():
    """A month that is long over, so it can be paid and its timesheets approved."""
    first_this = timezone.now().date().replace(day=1)
    first_prev = (first_this - timedelta(days=1)).replace(day=1)
    last_before = first_prev - timedelta(days=1)
    return last_before.year, last_before.month


def bounds():
    year, month = target_month()
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def set_salary(user, actor, amount="3000", kind="monthly", effective=date(2020, 1, 1), reason="Hired", **kwargs):
    return staff.set_pay_rate(
        user=user, kind=kind, amount=amount, effective_from=effective, reason=reason, actor=actor, **kwargs
    )


def worked(user, branch, hours, actor, day=10):
    """Record a shift that starts 06:00 UTC (09:00 in Addis Ababa) in the target month."""
    year, month = target_month()
    start = datetime(year, month, day, 6, 0, tzinfo=dt_timezone.utc)
    return staff.add_entry(
        user=user, branch=branch, clock_in_at=start, clock_out_at=start +
        timedelta(hours=hours),
        reason="Worked", actor=actor,
    )


def approve_hours(user, branch, actor):
    first, last = bounds()
    return staff.approve_timesheet(user=user, branch=branch, start_date=first, end_date=last, actor=actor)


def calc(org, actor):
    year, month = target_month()
    return payroll.calculate_run(organization=org, year=year, month=month, actor=actor)
