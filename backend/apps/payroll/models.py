from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models import F, Q

from apps.core.models import AppendOnlyModel, BaseModel, PublicIDModel
from apps.core.money import MoneyField


class RuleKind(models.TextChoices):
    OVERTIME = "overtime", "Overtime"
    INCOME_TAX = "income_tax", "Income tax"
    PENSION = "pension", "Pension"


class RunStatus(models.TextChoices):
    CALCULATED = "calculated", "Calculated"
    APPROVED = "approved", "Approved"
    DISCARDED = "discarded", "Discarded"


class RuleSet(PublicIDModel, AppendOnlyModel):
    """Dated rules. The newest row whose effective_from has arrived applies."""

    organization = models.ForeignKey(
        "tenancy.Organization", on_delete=models.PROTECT, related_name="rule_sets"
    )
    kind = models.CharField(max_length=12, choices=RuleKind.choices)
    effective_from = models.DateField()
    # numbers stored as exact text, never floats
    rules = models.JSONField(encoder=DjangoJSONEncoder)
    note = models.CharField(max_length=255, blank=True)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["organization", "kind",
                         "-effective_from", "-id"], name="ruleset_in_force"),
        ]


class PayrollRun(BaseModel):
    organization = models.ForeignKey(
        "tenancy.Organization", on_delete=models.PROTECT, related_name="payroll_runs"
    )
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    status = models.CharField(
        max_length=10, choices=RunStatus.choices, default=RunStatus.CALCULATED)
    # a copy of the rules applied
    rules_used = models.JSONField(default=dict, encoder=DjangoJSONEncoder)
    # anything changed after this makes the run stale
    inputs_as_of = models.DateTimeField()
    calculated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    discarded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    discarded_at = models.DateTimeField(null=True, blank=True)
    discard_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [
            # A discarded run steps aside so the month can be calculated again.
            models.UniqueConstraint(
                fields=["organization", "year", "month"], condition=~Q(status="discarded"),
                name="one_live_run_per_month",
            ),
            models.CheckConstraint(condition=Q(
                month__gte=1, month__lte=12), name="run_month_valid"),
            models.CheckConstraint(
                condition=~Q(approved_by=F("calculated_by")), name="run_approver_differs"
            ),
            models.CheckConstraint(
                condition=~Q(status="approved") | Q(
                    approved_by__isnull=False, approved_at__isnull=False),
                name="approved_run_has_approver",
            ),
            models.CheckConstraint(
                condition=~Q(status="discarded")
                | (Q(discarded_by__isnull=False, discarded_at__isnull=False) & ~Q(discard_reason="")),
                name="discarded_run_has_reason",
            ),
        ]


class PayrollLine(PublicIDModel, AppendOnlyModel):
    run = models.ForeignKey(
        PayrollRun, on_delete=models.PROTECT, related_name="lines")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payroll_lines")
    base_pay = MoneyField()
    overtime_pay = MoneyField()
    gross_pay = MoneyField()
    pension_employee = MoneyField()
    taxable_income = MoneyField()
    income_tax = MoneyField()
    net_pay = MoneyField()
    pension_employer = MoneyField()
    employer_cost = MoneyField()  # what this person cost the business
    approved_minutes = models.PositiveIntegerField()
    overtime_minutes = models.PositiveIntegerField()
    # how the numbers were reached
    details = models.JSONField(default=dict, encoder=DjangoJSONEncoder)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "run"],
                                name="payrollline_user_run")]
        constraints = [
            models.UniqueConstraint(
                fields=["run", "user"], name="uniq_person_per_run"),
            models.CheckConstraint(
                condition=Q(
                    base_pay__gte=0, overtime_pay__gte=0, income_tax__gte=0,
                    pension_employee__gte=0, pension_employer__gte=0, net_pay__gte=0,
                ),
                name="payrollline_non_negative",
            ),
            # The database refuses numbers that do not add up.
            models.CheckConstraint(
                condition=Q(gross_pay=F("base_pay") + F("overtime_pay")), name="line_gross_adds_up"
            ),
            models.CheckConstraint(
                condition=Q(net_pay=F("gross_pay") -
                            F("income_tax") - F("pension_employee")),
                name="line_net_adds_up",
            ),
            models.CheckConstraint(
                condition=Q(employer_cost=F("gross_pay") +
                            F("pension_employer")),
                name="line_employer_cost_adds_up",
            ),
        ]


class PayrollAllocation(AppendOnlyModel):
    """One person's employer cost, shared between the branches they worked at.
    branch = NULL means head office / not tied to a branch."""

    line = models.ForeignKey(
        PayrollLine, on_delete=models.PROTECT, related_name="allocations")
    branch = models.ForeignKey(
        "tenancy.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    minutes = models.PositiveIntegerField(default=0)
    cost = MoneyField()

    class Meta:
        indexes = [models.Index(fields=["branch", "line"],
                                name="alloc_branch_line")]
        constraints = [
            models.UniqueConstraint(
                fields=["line", "branch"], name="uniq_branch_per_line"),
            # NULLs never collide in a plain unique constraint, so head office needs its own.
            models.UniqueConstraint(
                fields=["line"], condition=Q(branch__isnull=True), name="one_head_office_share_per_line"
            ),
            models.CheckConstraint(condition=Q(
                cost__gte=0), name="allocation_cost_non_negative"),
        ]
