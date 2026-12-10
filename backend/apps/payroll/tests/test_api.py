import pytest

from apps.accounts.models import Role, RolePermission, User
from apps.accounts.services import assign_role
from apps.audit.models import AuditEntry
from apps.payroll import services
from apps.payroll.models import PayrollRun
from apps.tenancy.models import Organization

from .helpers import approve_hours, calc, set_salary, target_month, worked

RULES, RUNS, SLIPS = "/api/v1/payroll/rules/", "/api/v1/payroll/runs/", "/api/v1/me/payslips/"
PENSION = {"employee_rate": "0.07",
           "employer_rate": "0.11", "base": "base_pay"}


def run_url(run):
    return f"{RUNS}{run.public_id}/"


# ---------- who may see what ----------

@pytest.mark.django_db
def test_payroll_is_for_head_office_only(api_client, make_user, main, rules, owner, chain, worker):
    assert api_client.get(RUNS).status_code == 401
    set_salary(worker, owner)
    run = calc(owner.organization, chain)
    for name, role in (("bm", "Branch Manager"), ("w2", "Waiter"), ("c1", "Chef"), ("k1", "Storekeeper")):
        api_client.force_authenticate(user=make_user(name, role, main))
        assert api_client.get(RUNS).status_code == 403
        assert api_client.get(run_url(run)).status_code == 403
        assert api_client.get(RULES).status_code == 403
        assert api_client.post(
            RUNS, {"year": 2026, "month": 1}, format="json").status_code == 403
    api_client.force_authenticate(user=make_user("aud", "Auditor"))
    assert api_client.get(RUNS).status_code == 200            # may read
    assert api_client.get(RULES).status_code == 200
    assert api_client.post(
        RUNS, {"year": 2026, "month": 1}, format="json").status_code == 403  # may not run


# ---------- rules ----------

@pytest.mark.django_db
def test_head_office_manages_rules_through_the_api(api_client, chain):
    api_client.force_authenticate(user=chain)
    body = {"kind": "pension", "effective_from": "2021-01-01",
            "rules": PENSION, "note": "Initial"}
    created = api_client.post(RULES, body, format="json")
    assert created.status_code == 201
    assert (created.json()["kind"], created.json()["set_by"], created.json()["rules"]["employee_rate"]) == (
        "pension", "chain", "0.07",
    )
    assert len(api_client.get(RULES).json()) == 1
    assert len(api_client.get(f"{RULES}?kind=overtime").json()) == 0
    assert api_client.get(f"{RULES}?kind=bogus").status_code == 400
    for bad in (
        {**body, "rules": {"employee_rate": "0.9",
                           "employer_rate": "0.1", "base": "gross"}},
        {**body, "kind": "bonus"}, {**body,
                                    "effective_from": "soon"}, {**body, "rules": "text"},
    ):
        assert api_client.post(RULES, bad, format="json").status_code == 400
    assert AuditEntry.objects.filter(action="payroll_rules.set").count() == 1


# ---------- the run lifecycle ----------

@pytest.mark.django_db
def test_head_office_calculates_and_a_different_person_approves(api_client, org, rules, owner, chain, worker):
    set_salary(worker, owner)
    year, month = target_month()
    api_client.force_authenticate(user=chain)
    created = api_client.post(
        RUNS, {"year": year, "month": month}, format="json")
    assert created.status_code == 201
    body = created.json()
    assert (body["status"], body["people"], body["total_gross"], body["total_net"], body["total_employer_cost"]) == (
        "calculated", 1, "3000.00", "2611.00", "3330.00",
    )
    assert body["stale_reasons"] == []
    assert (body["lines"][0]["username"], body["lines"]
            [0]["net_pay"]) == ("worker", "2611.00")

    url = f"{RUNS}{body['public_id']}/"
    # Chain Manager has no payroll.approve
    assert api_client.post(f"{url}approve/").status_code == 403
    assert api_client.post(
        RUNS, {"year": year, "month": month}, format="json").status_code == 400  # duplicate

    api_client.force_authenticate(user=owner)
    approved = api_client.post(f"{url}approve/")
    assert approved.status_code == 200
    assert (approved.json()["status"], approved.json()
            ["approved_by"]) == ("approved", "owner")
    assert api_client.post(f"{url}approve/").status_code == 400
    assert api_client.post(
        f"{url}discard/", {"reason": "Oops"}, format="json").status_code == 400


@pytest.mark.django_db
def test_nobody_approves_their_own_calculation_through_the_api(api_client, org, rules, owner, worker):
    set_salary(worker, owner)
    year, month = target_month()
    api_client.force_authenticate(user=owner)
    body = api_client.post(
        RUNS, {"year": year, "month": month}, format="json").json()
    assert api_client.post(
        f"{RUNS}{body['public_id']}/approve/").status_code == 400


@pytest.mark.django_db
def test_discarding_needs_a_reason_and_lets_the_month_be_recalculated(api_client, org, rules, owner, chain, worker):
    set_salary(worker, owner)
    year, month = target_month()
    api_client.force_authenticate(user=chain)
    first = api_client.post(
        RUNS, {"year": year, "month": month}, format="json").json()
    url = f"{RUNS}{first['public_id']}/discard/"
    assert api_client.post(url, {}, format="json").status_code == 400
    discarded = api_client.post(url, {"reason": "Wrong hours"}, format="json")
    assert discarded.status_code == 200 and discarded.json()[
        "status"] == "discarded"
    assert api_client.post(
        RUNS, {"year": year, "month": month}, format="json").status_code == 201
    listed = api_client.get(RUNS).json()["results"]
    assert [row["status"] for row in listed] == ["calculated", "discarded"]
    assert "lines" not in listed[0]  # the list shows totals, not individuals


@pytest.mark.django_db
def test_bad_run_requests_are_rejected(api_client, rules, chain, worker, owner):
    api_client.force_authenticate(user=chain)
    for bad in ({}, {"year": 2026}, {"year": 1999, "month": 1}, {"year": 2026, "month": 13}, {"year": "x", "month": 1}):
        assert api_client.post(RUNS, bad, format="json").status_code == 400
    assert api_client.post(RUNS, {"year": 2026, "month": 1},
                           format="json").status_code == 400  # nobody is paid yet


@pytest.mark.django_db
def test_reading_a_run_is_audited_and_other_organizations_runs_are_invisible(
    api_client, org, rules, owner, chain, worker
):
    set_salary(worker, owner)
    run = calc(org, chain)
    api_client.force_authenticate(user=owner)
    assert api_client.get(run_url(run)).status_code == 200
    assert AuditEntry.objects.filter(
        action="payroll_run.viewed", actor=owner).count() == 1
    log = str(api_client.get("/api/v1/audit/").json())
    assert "payroll_run.viewed" in log and "2611.00" not in log and "3000.00" not in log

    rival = Organization.objects.create(name="Rival", slug="rival")
    stranger = User.objects.create_user(
        username="stranger", password="x-Strong-pass-1", organization=rival)
    foreign = PayrollRun.objects.create(
        organization=rival, year=2020, month=1, inputs_as_of=run.created_at, calculated_by=stranger
    )
    assert api_client.get(run_url(foreign)).status_code == 404
    assert [row["public_id"] for row in api_client.get(RUNS).json()["results"]] == [
        str(run.public_id)]


# ---------- payslips ----------

@pytest.mark.django_db
def test_staff_see_only_their_own_approved_payslips(api_client, org, rules, main, owner, chain, worker, make_user):
    colleague = make_user("colleague", "Waiter", main)
    set_salary(worker, owner, "3000", overtime_eligible=False)
    set_salary(colleague, owner, "5000")
    run = calc(org, chain)

    api_client.force_authenticate(user=worker)
    # nothing until a second person approves
    assert api_client.get(SLIPS).json()["results"] == []
    services.approve_run(run=run, actor=owner)

    slips = api_client.get(SLIPS).json()["results"]
    assert len(slips) == 1
    slip = slips[0]
    assert (slip["gross_pay"], slip["net_pay"], slip["income_tax"]) == (
        "3000.00", "2611.00", "179.00")
    assert not {"employer_cost", "pension_employer",
                "details", "user"} & set(slip)
    assert "5000" not in str(slips)

    api_client.force_authenticate(user=make_user("aud", "Auditor"))
    assert api_client.get(SLIPS).status_code == 403  # no payslip.view_own
    api_client.force_authenticate(user=None)
    assert api_client.get(SLIPS).status_code == 401


@pytest.mark.django_db
def test_the_overtime_flag_travels_through_the_pay_rate_api(api_client, owner, worker):
    api_client.force_authenticate(user=owner)
    url = f"/api/v1/staff/{worker.public_id}/pay-rates/"
    body = {"kind": "monthly", "amount": "2000",
            "effective_from": "2026-01-01", "reason": "Hired"}
    assert api_client.post(url, body, format="json").json()[
        "overtime_eligible"] is False
    assert api_client.post(url, {**body, "overtime_eligible": True, "effective_from": "2026-06-01",
                           "reason": "Promoted"}, format="json").json()["overtime_eligible"] is True


# ---------- labor cost report ----------

LABOR = "/api/v1/reports/labor-cost/"


def month_query(branch, **overrides):
    year, month = target_month()
    params = {"branch": str(branch.public_id), "month": f"{year}-{month:02d}"}
    params.update(overrides)
    return "?" + "&".join(f"{key}={value}" for key, value in params.items())


@pytest.fixture
def staffed_month(org, rules, main, table, menu, owner, chain, worker):
    """One salaried worker (100 a month, employer cost 111.00) who worked 10 approved hours at
    Main, and 200.00 of net sales with 80.00 of food cost, all in the target month."""
    from datetime import date

    from apps.orders import services as orders
    from apps.orders.models import Order

    org.prices_include_tax = False
    org.save()
    set_salary(worker, owner, "100")
    worked(worker, main, 10, chain)
    approve_hours(worker, main, chain)
    order, _ = orders.open_order(
        branch=main, actor=None, channel="waiter", table=table)
    orders.add_line(order=order, menu_item=menu.pizza, quantity=2)
    orders.send_to_kitchen(order=order)
    year, month = target_month()
    Order.objects.filter(pk=order.pk).update(
        business_date=date(year, month, 10))
    return calc(org, chain)


@pytest.mark.django_db
def test_labor_cost_waits_for_an_approved_run_then_shows_branch_totals(
    api_client, make_user, main, owner, staffed_month
):
    manager = make_user("bm", "Branch Manager", main)
    api_client.force_authenticate(user=manager)
    before = api_client.get(LABOR + month_query(main)).json()
    assert (before["payroll_status"], before["labor_cost"], before["net_sales"], before["cogs"]) == (
        "not_approved", None, "200.00", "80.00",
    )

    services.approve_run(run=staffed_month, actor=owner)
    body = api_client.get(LABOR + month_query(main)).json()
    assert body["payroll_status"] == "approved"
    assert (body["labor_cost"], body["staff_paid"],
            body["labor_hours"]) == ("111.00", 1, "10.00")
    assert (body["labor_cost_pct"], body["prime_cost"],
            body["prime_cost_pct"]) == ("0.5550", "191.00", "0.9550")
    assert (body["sales_per_labor_hour"],
            body["avg_labor_cost_per_hour"]) == ("20.00", "11.10")
    # totals only, never individuals
    assert "worker" not in str(body) and "line" not in body


@pytest.mark.django_db
def test_labor_cost_report_access_and_validation(api_client, org, make_user, main, bole, staffed_month):
    api_client.force_authenticate(user=make_user("w2", "Waiter", main))
    assert api_client.get(LABOR + month_query(main)).status_code == 403

    role = Role.objects.create(organization=org, name="Analyst")
    RolePermission.objects.create(role=role, codename="analytics.view")
    analyst = User.objects.create_user(
        username="analyst", password="x-Strong-pass-1", organization=org)
    assign_role(user=analyst, role=role, branch=main)
    api_client.force_authenticate(user=analyst)
    # sales yes, labor cost needs cost.view
    assert api_client.get(LABOR + month_query(main)).status_code == 403

    api_client.force_authenticate(user=make_user("bm", "Branch Manager", main))
    # another branch does not exist for you
    assert api_client.get(LABOR + month_query(bole)).status_code == 404
    for bad in ("?branch=nope&month=2026-01", f"?branch={main.public_id}", f"?branch={main.public_id}&month=2026-13",
                f"?branch={main.public_id}&month=January", ""):
        assert api_client.get(LABOR + bad).status_code == 400
