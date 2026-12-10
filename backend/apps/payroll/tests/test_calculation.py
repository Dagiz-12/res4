import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import assign_role
from apps.audit.models import AuditEntry
from apps.core.models import AppendOnlyError
from apps.payroll import services
from apps.payroll.models import PayrollAllocation, PayrollLine, PayrollRun
from apps.tenancy.models import Branch

from .helpers import approve_hours, calc, install_rules, set_salary, target_month, worked


def only_line(run):
    return run.lines.get()


# ---------- the main case: a monthly salary ----------

@pytest.mark.django_db
def test_a_full_month_salary_flows_through_pension_and_tax(org, rules, owner, chain, worker):
    set_salary(worker, owner)
    line = only_line(calc(org, chain))
    assert (line.base_pay, line.overtime_pay, line.gross_pay) == (
        Decimal("3000.00"), Decimal("0.00"), Decimal("3000.00"),
    )
    assert (line.pension_employee, line.taxable_income, line.income_tax, line.net_pay) == (
        Decimal("210.00"), Decimal("2790.00"), Decimal(
            "179.00"), Decimal("2611.00"),
    )
    assert (line.pension_employer, line.employer_cost) == (
        Decimal("330.00"), Decimal("3330.00"))
    assert (line.approved_minutes, line.overtime_minutes) == (0, 0)


@pytest.mark.django_db
def test_a_raise_part_way_through_the_month_is_prorated_by_days(org, rules, owner, chain, worker):
    year, month = target_month()
    days = calendar.monthrange(year, month)[1]
    set_salary(worker, owner, "3000")
    set_salary(worker, owner, "4000", effective=date(
        year, month, 16), reason="Raise")
    line = only_line(calc(org, chain))
    expected = ((Decimal(3000) * 15 + Decimal(4000) * (days - 15)
                 ) / days).quantize(Decimal("0.01"), ROUND_HALF_UP)
    assert line.base_pay == expected
    assert [(s["kind"], s["days"]) for s in line.details["rate_segments"]] == [
        ("monthly", 15), ("monthly", days - 15)]


@pytest.mark.django_db
def test_someone_who_starts_mid_month_is_paid_only_for_their_days(org, rules, owner, chain, worker):
    year, month = target_month()
    days = calendar.monthrange(year, month)[1]
    set_salary(worker, owner, "3000", effective=date(
        year, month, 21), reason="Hired")
    expected = (Decimal(3000) * (days - 20) /
                days).quantize(Decimal("0.01"), ROUND_HALF_UP)
    assert only_line(calc(org, chain)).base_pay == expected


@pytest.mark.django_db
def test_a_zero_rate_ends_pay_and_people_with_no_pay_are_skipped(org, rules, owner, chain, worker, make_user, main):
    leaver = make_user("leaver", "Waiter", main)
    set_salary(leaver, owner, "2000")
    set_salary(leaver, owner, "0", effective=date(
        2021, 1, 1), reason="Left the company")
    set_salary(worker, owner)
    run = calc(org, chain)
    assert [line.user.username for line in run.lines.select_related("user")] == [
        "worker"]


# ---------- overtime ----------

@pytest.mark.django_db
def test_overtime_is_paid_in_bands_for_eligible_staff(org, rules, main, owner, chain, worker):
    set_salary(worker, owner, "2000", overtime_eligible=True)
    worked(worker, main, 12, chain)
    approve_hours(worker, main, chain)
    line = only_line(calc(org, chain))
    # hourly equivalent 2000 / 200 = 10: 2h at 1.5 x 10 = 30, plus 2h at 2 x 10 = 40
    assert (line.base_pay, line.overtime_pay, line.gross_pay) == (
        Decimal("2000.00"), Decimal("70.00"), Decimal("2070.00"),
    )
    assert (line.approved_minutes, line.overtime_minutes) == (720, 240)
    assert (line.pension_employee, line.income_tax, line.net_pay) == (
        Decimal("140.00"), Decimal("93.00"), Decimal("1837.00"),
    )
    assert (line.pension_employer, line.employer_cost) == (
        Decimal("220.00"), Decimal("2290.00"))


@pytest.mark.django_db
def test_overtime_is_not_paid_unless_the_person_is_eligible(org, rules, main, owner, chain, worker):
    set_salary(worker, owner, "2000")  # not eligible
    worked(worker, main, 12, chain)
    approve_hours(worker, main, chain)
    line = only_line(calc(org, chain))
    assert (line.base_pay, line.overtime_pay, line.overtime_minutes) == (
        Decimal("2000.00"), Decimal("0.00"), 0)
    # the hours still count for branch labor allocation
    assert line.approved_minutes == 720


@pytest.mark.django_db
def test_hourly_staff_are_paid_for_hours_with_overtime_premium(org, rules, main, owner, chain, worker):
    set_salary(worker, owner, "20", kind="hourly", overtime_eligible=True)
    worked(worker, main, 8, chain, day=10)
    worked(worker, main, 10, chain, day=11)
    approve_hours(worker, main, chain)
    line = only_line(calc(org, chain))
    assert (line.base_pay, line.overtime_pay, line.gross_pay) == (
        Decimal("320.00"), Decimal("60.00"), Decimal(
            "380.00"),  # 16 regular hours, 2 overtime at 1.5
    )
    assert (line.pension_employee, line.income_tax, line.net_pay) == (
        Decimal("22.40"), Decimal("0.00"), Decimal("357.60"),
    )
    assert line.employer_cost == Decimal("415.20")


@pytest.mark.django_db
def test_people_whose_pay_depends_on_hours_need_approved_hours_first(org, rules, main, owner, chain, worker):
    set_salary(worker, owner, "20", kind="hourly")
    worked(worker, main, 8, chain)
    with pytest.raises(ValidationError) as caught:
        calc(org, chain)
    assert "worker" in str(caught.value)
    assert PayrollRun.objects.count() == 0
    approve_hours(worker, main, chain)
    assert only_line(calc(org, chain)).base_pay == Decimal("160.00")


@pytest.mark.django_db
def test_salaried_staff_are_never_blocked_by_unapproved_hours(org, rules, main, owner, chain, worker):
    set_salary(worker, owner)
    worked(worker, main, 8, chain)  # never approved
    line = only_line(calc(org, chain))
    assert (line.base_pay, line.approved_minutes) == (Decimal("3000.00"), 0)


# ---------- which rules apply ----------

@pytest.mark.django_db
def test_the_rules_in_force_on_the_last_day_of_the_month_are_used_and_remembered(org, rules, owner, chain, worker):
    year, month = target_month()
    set_salary(worker, owner)
    services.set_rules(
        organization=org, kind="pension", effective_from=date(year, month, 15),
        rules={"employee_rate": "0.08", "employer_rate": "0.11", "base": "base_pay"}, note="Rate change", actor=owner,
    )
    services.set_rules(  # next month's rule: not yet in force
        organization=org, kind="pension", effective_from=date(year + (month == 12), (month % 12) + 1, 1),
        rules={"employee_rate": "0.20", "employer_rate": "0.11", "base": "base_pay"}, note="Later", actor=owner,
    )
    run = calc(org, chain)
    assert only_line(run).pension_employee == Decimal("240.00")  # 8% of 3000
    assert run.rules_used["pension"]["rules"]["employee_rate"] == "0.08"
    assert set(run.rules_used) == {"overtime", "income_tax", "pension"}


@pytest.mark.django_db
def test_a_run_needs_rules_a_finished_month_and_someone_to_pay(org, owner, chain, worker):
    year, month = target_month()
    with pytest.raises(ValidationError):  # nobody has a pay rate
        install_rules(org, owner)
        calc(org, chain)
    set_salary(worker, owner)
    today = timezone.now().date()
    for bad_year, bad_month in ((today.year, today.month), (year, 13), (year, 0), (1999, 1)):
        with pytest.raises(ValidationError):
            services.calculate_run(
                organization=org, year=bad_year, month=bad_month, actor=chain)
    with pytest.raises(ValidationError):
        services.calculate_run(
            organization=org, year=year, month=month, actor=None)


@pytest.mark.django_db
def test_a_run_cannot_start_without_rules(org, owner, chain, worker):
    set_salary(worker, owner)
    with pytest.raises(ValidationError) as caught:
        calc(org, chain)
    assert "rules" in str(caught.value)
    assert PayrollRun.objects.count() == 0


# ---------- approval ----------

@pytest.mark.django_db
def test_a_run_needs_a_second_person_to_approve_and_is_then_final(org, rules, owner, chain, worker):
    set_salary(worker, owner)
    run = calc(org, chain)
    with pytest.raises(ValidationError):
        # you cannot approve what you calculated
        services.approve_run(run=run, actor=chain)
    with pytest.raises(IntegrityError), transaction.atomic():  # and the database agrees
        PayrollRun.objects.filter(pk=run.pk).update(approved_by=chain)
    approved = services.approve_run(run=run, actor=owner)
    assert (approved.status, approved.approved_by) == ("approved", owner)
    with pytest.raises(ValidationError):
        services.approve_run(run=run, actor=owner)
    with pytest.raises(ValidationError):
        services.discard_run(run=run, reason="Changed my mind", actor=chain)
    with pytest.raises(ValidationError):
        calc(org, chain)  # the month already has its run
    with pytest.raises(IntegrityError), transaction.atomic():
        PayrollRun.objects.filter(pk=run.pk).update(
            approved_by=None)  # an approved run must name its approver


@pytest.mark.django_db
def test_a_discarded_run_lets_the_month_be_calculated_again(org, rules, owner, chain, worker):
    set_salary(worker, owner)
    run = calc(org, chain)
    with pytest.raises(ValidationError):
        services.discard_run(run=run, reason="  ", actor=chain)
    discarded = services.discard_run(
        run=run, reason="Hours were missing", actor=chain)
    assert discarded.status == "discarded" and discarded.discard_reason == "Hours were missing"
    second = calc(org, chain)
    assert second.pk != run.pk and PayrollRun.objects.filter(
        status="calculated").count() == 1
    assert run.lines.count() == 1  # the discarded run's lines remain, as history


@pytest.mark.django_db
def test_a_run_goes_stale_when_its_inputs_change(org, rules, main, owner, chain, worker):
    set_salary(worker, owner, "20", kind="hourly")
    worked(worker, main, 8, chain, day=10)
    approve_hours(worker, main, chain)

    run = calc(org, chain)
    assert services.stale_reasons(run) == []

    set_salary(worker, owner, "25", kind="hourly",
               reason="Raise", effective=date(2020, 6, 1))
    assert services.stale_reasons(run) == [services.RATE_CHANGED]
    # a missed shift turns up and is approved
    worked(worker, main, 2, chain, day=12)
    approve_hours(worker, main, chain)
    services.set_rules(
        organization=org, kind="pension", effective_from=date(2020, 6, 1),
        rules={"employee_rate": "0.08", "employer_rate": "0.11", "base": "base_pay"}, note="", actor=owner,
    )
    assert set(services.stale_reasons(run)) == {
        services.RATE_CHANGED, services.RULES_CHANGED, services.HOURS_CHANGED}
    with pytest.raises(ValidationError) as caught:
        services.approve_run(run=run, actor=owner)
    assert "out of date" in str(caught.value)
    assert only_line(run).base_pay == Decimal(
        "160.00")  # the calculated figures never moved


# ---------- the cost is shared between branches ----------

@pytest.mark.django_db
def test_cost_is_shared_between_branches_by_hours_and_sums_exactly(org, rules, main, bole, owner, chain, worker):
    set_salary(worker, owner)  # employer cost 3330.00
    worked(worker, main, 7.5, chain, day=10)   # 450 minutes
    worked(worker, bole, 2.5, chain, day=11)   # 150 minutes
    approve_hours(worker, main, chain)
    approve_hours(worker, bole, chain)
    line = only_line(calc(org, chain))
    shares = {a.branch_id: (a.minutes, a.cost) for a in line.allocations.all()}
    assert shares == {main.pk: (450, Decimal(
        "2497.50")), bole.pk: (150, Decimal("832.50"))}
    assert sum(cost for _minutes, cost in shares.values()
               ) == line.employer_cost


@pytest.mark.django_db
def test_rounding_leftovers_never_change_the_total(org, rules, roles, main, bole, owner, chain, make_user):
    third = Branch.objects.create(organization=org, name="Piassa", code="PIA")
    multi = make_user("multi", "Waiter", main)
    assign_role(user=multi, role=roles["Waiter"], branch=bole)
    assign_role(user=multi, role=roles["Waiter"], branch=third)
    # employer cost 111.11: not divisible by three
    set_salary(multi, owner, "100.10")
    line = only_line(calc(org, chain))
    costs = sorted(a.cost for a in line.allocations.all())
    assert line.employer_cost == Decimal("111.11")
    assert costs == [Decimal("37.03"), Decimal("37.04"), Decimal("37.04")]
    assert sum(costs) == line.employer_cost
    assert all(a.minutes == 0 for a in line.allocations.all())


@pytest.mark.django_db
def test_people_tied_to_no_branch_are_head_office_cost(org, rules, owner, chain):
    office = User.objects.create_user(
        username="accountant", password="x-Strong-pass-1", organization=org)
    set_salary(office, owner)
    allocation = only_line(calc(org, chain)).allocations.get()
    assert (allocation.branch, allocation.cost) == (None, Decimal("3330.00"))


# ---------- integrity and privacy ----------

@pytest.mark.django_db
def test_the_database_refuses_payroll_lines_whose_numbers_do_not_add_up(org, rules, owner, chain, worker):
    set_salary(worker, owner)
    run = calc(org, chain)
    good = dict(
        run=run, user=owner, base_pay=Decimal("100"), overtime_pay=Decimal("0"), gross_pay=Decimal("100"),
        pension_employee=Decimal("7"), taxable_income=Decimal("93"), income_tax=Decimal("0"),
        net_pay=Decimal("93"), pension_employer=Decimal("11"), employer_cost=Decimal("111"),
        approved_minutes=0, overtime_minutes=0, details={},
    )
    for wrong in ({"gross_pay": Decimal("500")}, {"net_pay": Decimal("999")}, {"employer_cost": Decimal("1")}, {"income_tax": Decimal("-1")}):
        with pytest.raises(IntegrityError), transaction.atomic():
            PayrollLine.objects.create(**{**good, **wrong})
    PayrollLine.objects.create(**good)  # the consistent one is accepted


@pytest.mark.django_db
def test_lines_cannot_be_edited_or_deleted(org, rules, owner, chain, worker):
    set_salary(worker, owner)
    line = only_line(calc(org, chain))
    line.net_pay = Decimal("1")
    with pytest.raises(AppendOnlyError):
        line.save()
    with pytest.raises(AppendOnlyError):
        PayrollLine.objects.all().delete()
    with pytest.raises(AppendOnlyError):
        PayrollAllocation.objects.all().update(cost=0)


@pytest.mark.django_db
def test_the_audit_log_records_that_payroll_ran_but_never_amounts(org, rules, owner, chain, worker):
    set_salary(worker, owner)
    run = calc(org, chain)
    services.approve_run(run=run, actor=owner)
    text = " ".join(
        f"{e.summary} {e.before} {e.after}" for e in AuditEntry.objects.filter(action__startswith="payroll.")
    )
    assert "payroll.calculated" in {e.action for e in AuditEntry.objects.all()}
    for secret in ("3000", "2611", "3330", "179"):
        assert secret not in text


def test_payroll_data_is_not_browsable_in_the_admin():
    from django.contrib import admin

    from apps.payroll.models import PayrollAllocation, PayrollLine, PayrollRun

    for model in (PayrollRun, PayrollLine, PayrollAllocation):
        assert model not in admin.site._registry
