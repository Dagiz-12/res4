from decimal import Decimal

from rest_framework import serializers

from apps.accounts.authz import branches_for
from apps.accounts.models import User
from apps.core.money import quantize_money
from apps.tenancy.models import Branch

from .models import PayKind, PayRate, Timesheet, TimeEntry


class TimeEntrySerializer(serializers.ModelSerializer):
    user = serializers.SlugRelatedField(slug_field="public_id", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    created_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    minutes = serializers.SerializerMethodField()
    locked = serializers.SerializerMethodField()

    class Meta:
        model = TimeEntry
        fields = [
            "public_id", "user", "username", "branch", "clock_in_at", "clock_out_at", "business_date",
            "minutes", "source", "edited", "note", "created_by", "locked", "voided_at", "void_reason",
        ]

    def get_minutes(self, obj):
        if obj.clock_out_at is None:
            return None
        return int((obj.clock_out_at - obj.clock_in_at).total_seconds() // 60)

    def get_locked(self, obj):
        return obj.timesheet_id is not None


class TimesheetSerializer(serializers.ModelSerializer):
    user = serializers.SlugRelatedField(slug_field="public_id", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)
    approved_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)
    hours = serializers.SerializerMethodField()

    class Meta:
        model = Timesheet
        fields = [
            "public_id", "user", "username", "branch", "start_date", "end_date",
            "entries_count", "total_minutes", "hours", "approved_by", "approved_at",
        ]

    def get_hours(self, obj):
        return str((Decimal(obj.total_minutes) / 60).quantize(Decimal("0.01")))


class ClockInSerializer(serializers.Serializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = branches_for(
            self.context["request"].user, "time.clock")


class AddEntrySerializer(serializers.Serializer):
    user = serializers.SlugRelatedField(
        slug_field="public_id", queryset=User.objects.none())
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    clock_in_at = serializers.DateTimeField()
    clock_out_at = serializers.DateTimeField()
    reason = serializers.CharField(max_length=255)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request_user = self.context["request"].user
        self.fields["branch"].queryset = branches_for(
            request_user, "time.manage")
        self.fields["user"].queryset = User.objects.filter(
            organization_id=request_user.organization_id)


class CorrectEntrySerializer(serializers.Serializer):
    clock_in_at = serializers.DateTimeField(required=False)
    clock_out_at = serializers.DateTimeField(required=False)
    reason = serializers.CharField(max_length=255)


class VoidEntrySerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class ApproveTimesheetSerializer(serializers.Serializer):
    user = serializers.SlugRelatedField(
        slug_field="public_id", queryset=User.objects.none())
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    start_date = serializers.DateField()
    end_date = serializers.DateField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request_user = self.context["request"].user
        self.fields["branch"].queryset = branches_for(
            request_user, "timesheet.approve")
        self.fields["user"].queryset = User.objects.filter(
            organization_id=request_user.organization_id)


class PayRateSerializer(serializers.ModelSerializer):
    set_by = serializers.SlugRelatedField(
        slug_field="username", read_only=True)

    class Meta:
        model = PayRate
        fields = ["public_id", "kind", "amount",
                  "effective_from", "reason", "set_by", "created_at", "overtime_eligible"]


class SetPayRateSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=PayKind.values)
    amount = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0"))
    effective_from = serializers.DateField()
    reason = serializers.CharField(max_length=255)
    overtime_eligible = serializers.BooleanField(default=False)
