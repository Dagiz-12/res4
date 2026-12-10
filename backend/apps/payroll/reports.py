import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Count, Sum

from apps.analytics.reports import sales_summary
from apps.core.money import quantize_money

from .models import PayrollAllocation, PayrollRun, RunStatus

ZERO = Decimal(0)
RATIO = Decimal("0.0001")


def _ratio(numerator, denominator):
    if denominator is None or denominator <= 0:
        return None
    return (Decimal(numerator) / Decimal(denominator)).quantize(RATIO, ROUND_HALF_UP)


def labor_cost(branch, year, month):
    """Labor cost and prime cost for one branch and month. Only an APPROVED payroll run counts."""
    first = date(year, month, 1)
    last = date(year, month, calendar.monthrange(year, month)[1])
    sales = sales_summary(branch, first, last)["totals"]
    net_sales, cogs = sales["net_sales"], sales["cogs"]
    run = PayrollRun.objects.filter(
        organization=branch.organization, year=year, month=month, status=RunStatus.APPROVED
    ).first()
    report = {
        "branch": branch.public_id, "month": f"{year}-{month:02d}",
        "payroll_status": "approved" if run else "not_approved",
        "net_sales": net_sales, "cogs": cogs, "food_cost_pct": sales["food_cost_pct"],
        "cost_incomplete_lines": sales["cost_incomplete_lines"],
        "labor_cost": None, "staff_paid": None, "labor_hours": None, "labor_cost_pct": None,
        "prime_cost": None, "prime_cost_pct": None, "sales_per_labor_hour": None,
        "avg_labor_cost_per_hour": None,
    }
    if run is None:
        return report

    shares = PayrollAllocation.objects.filter(line__run=run, branch=branch).aggregate(
        cost=Sum("cost"), minutes=Sum("minutes"), staff=Count("line", distinct=True)
    )
    labor = quantize_money(shares["cost"] or ZERO)
    minutes = shares["minutes"] or 0
    hours = Decimal(minutes) / 60
    report.update(
        labor_cost=labor, staff_paid=shares["staff"], labor_hours=hours.quantize(
            Decimal("0.01")),
        labor_cost_pct=_ratio(labor, net_sales), prime_cost=quantize_money(cogs + labor),
        prime_cost_pct=_ratio(cogs + labor, net_sales),
        sales_per_labor_hour=quantize_money(
            net_sales / hours) if minutes else None,
        avg_labor_cost_per_hour=quantize_money(
            labor / hours) if minutes else None,
    )
    return report
