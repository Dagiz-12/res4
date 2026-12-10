import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import RoleAssignment
from apps.audit import services as audit
from apps.core.money import quantize_money
from apps.staff.models import PayKind, PayRate, TimeEntry

from .models import PayrollAllocation, PayrollLine, PayrollRun, RuleKind, RuleSet, RunStatus
from .rules import income_tax, normalise_rules, split_overtime

ZERO = Decimal(0)
DUPLICATE = "There is already a payroll run for this month. Discard it first if you need to calculate again."
RULES_CHANGED = "Payroll rules changed after this run was calculated."
RATE_CHANGED = "A pay rate was changed after this run was calculated."
HOURS_CHANGED = "Hours changed after this run was calculated."


def month_bounds(year, month):
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


# ---------- rules ----------

def rule_in_force(organization, kind, on_date):
    return (
        RuleSet.objects.filter(organization=organization,
                               kind=kind, effective_from__lte=on_date)
        .order_by("-effective_from", "-id")
        .first()
    )


@transaction.atomic
def set_rules(*, organization, kind, effective_from, rules, note, actor):
    if actor is None:
        raise ValidationError("This must be done by a person.")
    if organization is None or actor.organization_id != organization.pk:
        raise ValidationError("You do not belong to this organization.")
    try:
        kind = RuleKind(kind)
    except ValueError:
        raise ValidationError("Unknown kind of rules.")
    note = (note or "").strip()
    if len(note) > 255:
        raise ValidationError("The note is limited to 255 characters.")
    normalised = normalise_rules(kind.value, rules)
    row = RuleSet.objects.create(
        organization=organization, kind=kind, effective_from=effective_from,
        rules=normalised, note=note, set_by=actor,
    )
    audit.record(
        action="payroll_rules.set", actor=actor, organization=organization, obj=row,
        summary=f"{kind.label} rules set, effective {effective_from}",
        after={"kind": kind.value, "effective_from": effective_from},
    )
    return row


# ---------- the calculation ----------

def _rate_on(rates, day):
    """The pay rate in force on `day`. `rates` is ascending by (effective_from, id)."""
    found = None
    for rate in rates:
        if rate.effective_from <= day:
            found = rate
        else:
            break
    return found


def _pay_for(rates, days, minutes_by_day, overtime):
    """One person's base and overtime pay for the month, unrounded, day by day."""
    divisor = Decimal(overtime["monthly_hours_divisor"])
    bands = [(Decimal(b["after_hours"]) * 60, Decimal(b["multiplier"]))
             for b in overtime["bands"]]
    count = len(days)
    base = overtime_pay = ZERO
    overtime_minutes = 0
    segments = {}  # rate pk -> (rate, days covered), in order of first use
    for day in days:
        rate = _rate_on(rates, day)
        if rate is None:
            continue
        segments[rate.pk] = (rate, segments.get(rate.pk, (rate, 0))[1] + 1)
        minutes = minutes_by_day.get(day, 0)
        parts = split_overtime(
            minutes, bands) if rate.overtime_eligible else []
        ot_minutes = sum((part_minutes for part_minutes, _ in parts), ZERO)
        if rate.kind == PayKind.MONTHLY:
            base += rate.amount / count               # a share of the salary for this day
            hourly = rate.amount / divisor            # what an hour of that salary is worth
        else:
            base += (Decimal(minutes) - ot_minutes) / 60 * rate.amount
            hourly = rate.amount
        for part_minutes, multiplier in parts:
            overtime_pay += part_minutes / 60 * hourly * multiplier
        overtime_minutes += int(ot_minutes)
    return {
        "base": base, "overtime": overtime_pay, "overtime_minutes": overtime_minutes,
        "segments": list(segments.values()),
        "hours_matter": any(r.kind == PayKind.HOURLY or r.overtime_eligible for r, _ in segments.values()),
    }


def split_cost(total, weights):
    """Share `total` between (key, weight, minutes) entries so the parts sum EXACTLY to it.
    Rounding leftovers go to the biggest share (ties: the lowest key)."""
    weight_sum = sum((weight for _key, weight, *_ in weights), ZERO)
    parts = {key: quantize_money(total * weight / weight_sum)
             for key, weight, *_ in weights}
    leftover = total - sum(parts.values(), ZERO)
    target = sorted(weights, key=lambda item: (-item[1], str(item[0])))[0][0]
    parts[target] += leftover
    return parts


@transaction.atomic
def calculate_run(*, organization, year, month, actor):
    started = timezone.now()
    if actor is None:
        raise ValidationError("This must be done by a person.")
    if organization is None or actor.organization_id != organization.pk:
        raise ValidationError("You do not belong to this organization.")
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        raise ValidationError("Choose a valid year and month.")
    first, last = month_bounds(year, month)
    if last >= started.date():
        raise ValidationError(
            "That month is not over yet. Run payroll after its last day.")
    if PayrollRun.objects.filter(
        organization=organization, year=year, month=month
    ).exclude(status=RunStatus.DISCARDED).exists():
        raise ValidationError(DUPLICATE)

    in_force = {}
    for kind in RuleKind:
        row = rule_in_force(organization, kind.value, last)
        if row is None:
            raise ValidationError(
                f"No {kind.label.lower()} rules are in force for {last:%B %Y}. Add them first."
            )
        in_force[kind.value] = row
    overtime_rules = in_force["overtime"].rules
    tax_rules = in_force["income_tax"].rules
    pension_rules = in_force["pension"].rules

    rates_by_user, users = defaultdict(list), {}
    rates = (
        PayRate.objects.filter(
            user__organization=organization, effective_from__lte=last)
        .select_related("user")
        .order_by("user_id", "effective_from", "id")
    )
    for rate in rates:
        rates_by_user[rate.user_id].append(rate)
        users[rate.user_id] = rate.user
    if not rates_by_user:
        raise ValidationError("Nobody has a pay rate in force for that month.")

    days = [first + timedelta(days=offset) for offset in range(last.day)]
    entries = TimeEntry.objects.filter(
        user_id__in=list(rates_by_user), voided_at__isnull=True,
        business_date__gte=first, business_date__lte=last,
    )
    minutes_by_day = defaultdict(lambda: defaultdict(int))
    minutes_by_branch = defaultdict(lambda: defaultdict(int))
    approved = entries.filter(timesheet__isnull=False,
                              clock_out_at__isnull=False)
    for row in approved.values("user_id", "branch_id", "business_date", "clock_in_at", "clock_out_at"):
        minutes = int(
            (row["clock_out_at"] - row["clock_in_at"]).total_seconds() // 60)
        minutes_by_day[row["user_id"]][row["business_date"]] += minutes
        minutes_by_branch[row["user_id"]][row["branch_id"]] += minutes

    pay = {
        user_id: _pay_for(user_rates, days,
                          minutes_by_day[user_id], overtime_rules)
        for user_id, user_rates in rates_by_user.items()
    }

    # People whose pay depends on hours must have approved hours, or they would be underpaid.
    dependent = [user_id for user_id,
                 info in pay.items() if info["hours_matter"]]
    if dependent:
        waiting = sorted(set(
            entries.filter(user_id__in=dependent, timesheet__isnull=True).values_list(
                "user__username", flat=True)
        ))
        if waiting:
            raise ValidationError(
                "These people have hours that are not approved yet: "
                + ", ".join(waiting[:10]) + ". Approve their timesheets first."
            )

    role_branches = defaultdict(set)
    assignments = RoleAssignment.objects.filter(
        user_id__in=list(rates_by_user), revoked_at__isnull=True, branch__isnull=False
    ).values_list("user_id", "branch_id")
    for user_id, branch_id in assignments:
        role_branches[user_id].add(branch_id)

    built = []
    for user_id in sorted(pay, key=lambda uid: users[uid].username):
        info = pay[user_id]
        base_pay = quantize_money(info["base"])
        overtime_pay = quantize_money(info["overtime"])
        gross = base_pay + overtime_pay
        if gross == 0:
            # nobody is paid for this month (for example, left before it began)
            continue
        basis = base_pay if pension_rules["base"] == "base_pay" else gross
        employee_pension = quantize_money(
            basis * Decimal(pension_rules["employee_rate"]))
        employer_pension = quantize_money(
            basis * Decimal(pension_rules["employer_rate"]))
        taxable = gross - \
            employee_pension if tax_rules["pension_deductible"] else gross
        tax = quantize_money(income_tax(taxable, tax_rules["brackets"]))
        net = gross - tax - employee_pension
        if net < 0:
            raise ValidationError(
                f"The rules produce a negative net pay for {users[user_id].username}.")

        minutes_here = minutes_by_branch[user_id]
        if sum(minutes_here.values()) > 0:
            weights = [(branch_id, Decimal(m), m)
                       for branch_id, m in sorted(minutes_here.items())]
        elif role_branches[user_id]:
            weights = [(branch_id, Decimal(1), 0)
                       for branch_id in sorted(role_branches[user_id])]
        else:
            weights = [(None, Decimal(1), 0)]  # head office
        built.append(
            (
                user_id,
                {
                    "base_pay": base_pay, "overtime_pay": overtime_pay, "gross_pay": gross,
                    "pension_employee": employee_pension, "taxable_income": taxable,
                    "income_tax": tax, "net_pay": net, "pension_employer": employer_pension,
                    "employer_cost": gross + employer_pension,
                    "approved_minutes": sum(minutes_by_day[user_id].values()),
                    "overtime_minutes": info["overtime_minutes"],
                    "details": {
                        "days_in_month": len(days), "hours_matter": info["hours_matter"],
                        "rate_segments": [
                            {
                                "rate": str(rate.public_id), "kind": rate.kind, "amount": rate.amount,
                                "days": covered, "overtime_eligible": rate.overtime_eligible,
                            }
                            for rate, covered in info["segments"]
                        ],
                    },
                },
                weights,
            )
        )
    if not built:
        raise ValidationError("Nobody earns anything in that month.")

    snapshot = {
        kind: {
            "public_id": str(row.public_id), "effective_from": row.effective_from.isoformat(),
            "rules": row.rules,
        }
        for kind, row in in_force.items()
    }
    try:
        with transaction.atomic():  # a savepoint: a lost race must not poison the outer transaction
            run = PayrollRun.objects.create(
                organization=organization, year=year, month=month, rules_used=snapshot,
                inputs_as_of=started, calculated_by=actor,
            )
    except IntegrityError:
        raise ValidationError(DUPLICATE)

    for user_id, fields, weights in built:
        line = PayrollLine.objects.create(
            run=run, user=users[user_id], **fields)
        costs = split_cost(fields["employer_cost"], weights)
        PayrollAllocation.objects.bulk_create(
            [
                PayrollAllocation(line=line, branch_id=key,
                                  minutes=minutes, cost=costs[key])
                for key, _weight, minutes in weights
            ]
        )
    audit.record(
        action="payroll.calculated", actor=actor, organization=organization, obj=run,
        summary=f"Payroll for {first:%B %Y} calculated for {len(built)} people",
        after={"year": year, "month": month, "people": len(
            built)},  # counts only, never amounts
    )
    return run


# ---------- approving ----------

def stale_reasons(run):
    """Why this run no longer matches the data it was calculated from."""
    if run.status != RunStatus.CALCULATED:
        return []
    first, last = month_bounds(run.year, run.month)
    reasons = []
    if PayRate.objects.filter(
        user__organization=run.organization, effective_from__lte=last, created_at__gt=run.inputs_as_of
    ).exists():
        reasons.append(RATE_CHANGED)
    if RuleSet.objects.filter(
        organization=run.organization, effective_from__lte=last, created_at__gt=run.inputs_as_of
    ).exists():
        reasons.append(RULES_CHANGED)
    hour_dependent = [line.user_id for line in run.lines.all(
    ) if line.details.get("hours_matter")]
    if hour_dependent and TimeEntry.objects.filter(
        user_id__in=hour_dependent, business_date__gte=first, business_date__lte=last,
        updated_at__gt=run.inputs_as_of,
    ).exists():
        reasons.append(HOURS_CHANGED)
    return reasons


def _locked_run(run):
    return PayrollRun.objects.select_for_update(of=("self",)).select_related("organization").get(pk=run.pk)


@transaction.atomic
def approve_run(*, run, actor):
    if actor is None:
        raise ValidationError("This must be done by a person.")
    run = _locked_run(run)
    if actor.organization_id != run.organization_id:
        raise ValidationError("You do not belong to this organization.")
    if run.status != RunStatus.CALCULATED:
        raise ValidationError("Only a calculated run can be approved.")
    if run.calculated_by_id == actor.pk:
        raise ValidationError(
            "A different person must approve this run: you calculated it.")
    reasons = stale_reasons(run)
    if reasons:
        raise ValidationError("This run is out of date. " +
                              " ".join(reasons) + " Discard it and calculate again.")
    run.status = RunStatus.APPROVED
    run.approved_by = actor
    run.approved_at = timezone.now()
    run.save(update_fields=["status", "approved_by",
             "approved_at", "updated_at"])
    audit.record(
        action="payroll.approved", actor=actor, organization=run.organization, obj=run,
        summary=f"Payroll for {run.year}-{run.month:02d} approved",
        after={"year": run.year, "month": run.month,
               "people": run.lines.count()},
    )
    return run


@transaction.atomic
def discard_run(*, run, reason, actor):
    if actor is None:
        raise ValidationError("This must be done by a person.")
    run = _locked_run(run)
    if actor.organization_id != run.organization_id:
        raise ValidationError("You do not belong to this organization.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required.")
    if len(reason) > 255:
        raise ValidationError("The reason is limited to 255 characters.")
    if run.status != RunStatus.CALCULATED:
        raise ValidationError(
            "Only a run that has not been approved can be discarded.")
    run.status = RunStatus.DISCARDED
    run.discarded_by = actor
    run.discarded_at = timezone.now()
    run.discard_reason = reason
    run.save(update_fields=["status", "discarded_by",
             "discarded_at", "discard_reason", "updated_at"])
    audit.record(
        action="payroll.discarded", actor=actor, organization=run.organization, obj=run,
        summary=f"Payroll for {run.year}-{run.month:02d} discarded", after={"reason": reason},
    )
    return run
