from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.models import User
from apps.audit.models import AuditEntry
from apps.core.models import AppendOnlyError
from apps.payroll import services
from apps.payroll.models import RuleSet
from apps.payroll.rules import income_tax, split_overtime
from apps.tenancy.models import Organization

BRACKETS = [
    {"up_to": "1000", "rate": "0"},
    {"up_to": "3000", "rate": "0.10"},
    {"up_to": None, "rate": "0.20"},
]
BANDS = [(Decimal(480), Decimal("1.5")), (Decimal(600), Decimal("2"))]


def test_tax_is_charged_only_on_the_slice_inside_each_bracket():
    assert income_tax(Decimal("357.60"), BRACKETS) == Decimal("0")
    assert income_tax(Decimal("2790"), BRACKETS) == Decimal(
        "179")       # 1790 x 10%
    assert income_tax(Decimal("4650"), BRACKETS) == Decimal(
        "530")       # 200 + 1650 x 20%
    assert income_tax(Decimal("3000"), BRACKETS) == Decimal("200")


def test_a_days_minutes_are_split_into_overtime_bands():
    # exactly 8 hours: none
    assert split_overtime(480, BANDS) == []
    assert split_overtime(600, BANDS) == [(Decimal(120), Decimal("1.5"))]
    assert split_overtime(720, BANDS) == [
        (Decimal(120), Decimal("1.5")), (Decimal(120), Decimal("2"))]
    assert split_overtime(0, BANDS) == []


@pytest.mark.django_db
def test_rules_are_stored_as_exact_text_and_audited(org, owner):
    row = services.set_rules(
        organization=org, kind="pension", effective_from=date(2021, 1, 1),
        rules={"employee_rate": 0.07, "employer_rate": 0.11, "base": "gross"}, note=" a note ", actor=owner,
    )
    assert row.rules == {"employee_rate": "0.07",
                         "employer_rate": "0.11", "base": "gross"}
    assert row.note == "a note"
    entry = AuditEntry.objects.get(action="payroll_rules.set")
    assert entry.actor == owner and entry.after["kind"] == "pension"
    row.note = "changed"
    with pytest.raises(AppendOnlyError):
        row.save()


@pytest.mark.django_db
def test_the_rules_in_force_depend_on_the_date_and_the_newest_wins(org, owner):
    def pension(rate, effective):
        return services.set_rules(
            organization=org, kind="pension", effective_from=effective,
            rules={"employee_rate": rate, "employer_rate": "0.11", "base": "base_pay"}, note="", actor=owner,
        )

    pension("0.05", date(2020, 1, 1))
    pension("0.07", date(2022, 1, 1))
    pension("0.08", date(2022, 1, 1))  # same date: the newer entry supersedes
    def in_force(day): return services.rule_in_force(org, "pension", day)
    assert in_force(date(2019, 12, 31)) is None
    assert in_force(date(2021, 6, 1)).rules["employee_rate"] == "0.05"
    assert in_force(date(2023, 1, 1)).rules["employee_rate"] == "0.08"
    assert RuleSet.objects.count() == 3  # nothing was overwritten


@pytest.mark.django_db
def test_invalid_rules_are_rejected(org, owner):
    good_pension = {"employee_rate": "0.07",
                    "employer_rate": "0.11", "base": "gross"}
    good_overtime = {"monthly_hours_divisor": "200", "bands": []}
    stranger = User.objects.create_user(
        username="stranger", password="x-Strong-pass-1",
        organization=Organization.objects.create(name="Rival", slug="rival"),
    )
    bad = [
        ("pension", {"employee_rate": "0.07", "employer_rate": "0.11"}),
        ("pension", {**good_pension, "employee_rate": "0.9"}),
        ("pension", {**good_pension, "employee_rate": "x"}),
        ("pension", {**good_pension, "employee_rate": "NaN"}),
        ("pension", {**good_pension, "base": "net"}),
        ("pension", {**good_pension, "extra": 1}),
        ("income_tax", {"brackets": [], "pension_deductible": True}),
        ("income_tax", {"brackets": [
         {"up_to": "1000", "rate": "0.1"}], "pension_deductible": True}),
        ("income_tax", {"brackets": [
         {"up_to": None, "rate": "0.9"}], "pension_deductible": True}),
        ("income_tax", {"brackets": [
         {"up_to": None, "rate": "0.1"}], "pension_deductible": "yes"}),
        ("income_tax", {"brackets": [
            {"up_to": "2000", "rate": "0.1"}, {"up_to": "1000",
                                               "rate": "0.2"}, {"up_to": None, "rate": "0.3"},
        ], "pension_deductible": True}),
        ("overtime", {**good_overtime, "monthly_hours_divisor": "0"}),
        ("overtime", {**good_overtime, "bands": [
            {"after_hours": "10", "multiplier": "2"}, {
                "after_hours": "8", "multiplier": "1.5"},
        ]}),
        ("overtime", {**good_overtime,
         "bands": [{"after_hours": "8", "multiplier": "0.5"}]}),
        ("overtime", {**good_overtime,
         "bands": [{"after_hours": "8.123", "multiplier": "1.5"}]}),
        ("overtime", "not an object"),
        ("bonus", {}),
    ]
    for kind, body in bad:
        with pytest.raises(ValidationError):
            services.set_rules(
                organization=org, kind=kind, effective_from=date(2021, 1, 1), rules=body, note="", actor=owner
            )
    with pytest.raises(ValidationError):  # nobody sets another organization's rules
        services.set_rules(organization=org, kind="pension", effective_from=date(
            2021, 1, 1), rules=good_pension, note="", actor=stranger)
    with pytest.raises(ValidationError):
        services.set_rules(organization=org, kind="pension", effective_from=date(
            2021, 1, 1), rules=good_pension, note="", actor=None)
    assert RuleSet.objects.count() == 0
