from decimal import Decimal

from rest_framework import serializers

from apps.core.money import quantize_money

from . import services
from .models import PayrollLine, PayrollRun, RuleKind, RuleSet


class RuleSetSerializer(serializers.ModelSerializer):
    set_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)

    class Meta:
        model = RuleSet
        fields = ["public_id", "kind", "effective_from",
                  "rules", "note", "set_by", "created_at"]


class CreateRuleSetSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=RuleKind.values)
    effective_from = serializers.DateField()
    rules = serializers.JSONField()
    note = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default="")


class CalculateRunSerializer(serializers.Serializer):
    year = serializers.IntegerField(min_value=2000, max_value=2100)
    month = serializers.IntegerField(min_value=1, max_value=12)


class DiscardRunSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class PayrollLineSerializer(serializers.ModelSerializer):
    user = serializers.SlugRelatedField(slug_field="public_id", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = PayrollLine
        fields = [
            "public_id", "user", "username", "base_pay", "overtime_pay", "gross_pay",
            "pension_employee", "taxable_income", "income_tax", "net_pay", "pension_employer",
            "employer_cost", "approved_minutes", "overtime_minutes", "details",
        ]


class PayrollRunSerializer(serializers.ModelSerializer):
    calculated_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    approved_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    discarded_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    people = serializers.SerializerMethodField()
    total_gross = serializers.SerializerMethodField()
    total_net = serializers.SerializerMethodField()
    total_employer_cost = serializers.SerializerMethodField()

    class Meta:
        model = PayrollRun
        fields = [
            "public_id", "year", "month", "status", "calculated_by", "approved_by", "approved_at",
            "discarded_by", "discarded_at", "discard_reason", "created_at",
            "people", "total_gross", "total_net", "total_employer_cost",
        ]

    # n_people and sum_* are annotated by the view: one query for a whole page.
    def get_people(self, obj):
        return getattr(obj, "n_people", 0)

    def _money(self, value):
        return str(quantize_money(value or Decimal(0)))

    def get_total_gross(self, obj):
        return self._money(getattr(obj, "sum_gross", None))

    def get_total_net(self, obj):
        return self._money(getattr(obj, "sum_net", None))

    def get_total_employer_cost(self, obj):
        return self._money(getattr(obj, "sum_cost", None))


class PayrollRunDetailSerializer(PayrollRunSerializer):
    lines = PayrollLineSerializer(many=True, read_only=True)
    stale_reasons = serializers.SerializerMethodField()

    class Meta(PayrollRunSerializer.Meta):
        fields = PayrollRunSerializer.Meta.fields + ["lines", "stale_reasons"]

    def get_stale_reasons(self, obj):
        return services.stale_reasons(obj)


class PayslipSerializer(serializers.ModelSerializer):
    # Deliberately no employer pension, employer cost or details: an employee sees their
    # own pay, not what they cost the business.
    year = serializers.IntegerField(source="run.year", read_only=True)
    month = serializers.IntegerField(source="run.month", read_only=True)
    approved_at = serializers.DateTimeField(
        source="run.approved_at", read_only=True)

    class Meta:
        model = PayrollLine
        fields = [
            "public_id", "year", "month", "base_pay", "overtime_pay", "gross_pay",
            "pension_employee", "taxable_income", "income_tax", "net_pay",
            "approved_minutes", "overtime_minutes", "approved_at",
        ]
