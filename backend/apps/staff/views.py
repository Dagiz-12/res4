from datetime import date

from django.shortcuts import get_object_or_404
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authz import can
from apps.accounts.models import User
from apps.accounts.permissions import requires
from apps.accounts.scoping import scoped
from apps.audit import services as audit
from apps.core.api import date_range, domain_errors, uuid_param
from apps.core.pagination import StandardPagination

from . import services
from .models import PayRate, Timesheet, TimeEntry
from .serializers import (
    AddEntrySerializer, ApproveTimesheetSerializer, ClockInSerializer, CorrectEntrySerializer,
    PayRateSerializer, SetPayRateSerializer, TimeEntrySerializer, TimesheetSerializer,
    VoidEntrySerializer,
)


def _entries():
    return TimeEntry.objects.select_related("user", "branch", "created_by")


def _optional_date(request, name):
    raw = request.query_params.get(name)
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise serializers.ValidationError({name: "Use the format YYYY-MM-DD."})


class ClockInView(APIView):
    permission_classes = [requires("time.clock")]

    def post(self, request):
        serializer = ClockInSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            entry = services.clock_in(
                user=request.user, branch=serializer.validated_data["branch"])
        return Response(
            TimeEntrySerializer(_entries().get(pk=entry.pk)
                                ).data, status=status.HTTP_201_CREATED
        )


class ClockOutView(APIView):
    permission_classes = [requires("time.clock")]

    def post(self, request):
        with domain_errors():
            entry = services.clock_out(user=request.user)
        return Response(TimeEntrySerializer(_entries().get(pk=entry.pk)).data)


class MyTimeView(ListAPIView):
    serializer_class = TimeEntrySerializer
    permission_classes = [requires("time.clock")]
    pagination_class = StandardPagination

    def get_queryset(self):
        start, end = date_range(self.request)
        return (
            _entries()
            .filter(
                user=self.request.user, business_date__gte=start, business_date__lte=end,
                voided_at__isnull=True,
            )
            .order_by("-clock_in_at", "-id")
        )


class TimeEntryViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    serializer_class = TimeEntrySerializer
    pagination_class = StandardPagination

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [requires("time.view")()]
        return [requires("time.manage")()]

    def get_queryset(self):
        queryset = scoped(_entries(), self.request.user, "time.view")
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        person = uuid_param(self.request, "user")
        if person:
            queryset = queryset.filter(user__public_id=person)
        start, end = _optional_date(
            self.request, "from"), _optional_date(self.request, "to")
        if start:
            queryset = queryset.filter(business_date__gte=start)
        if end:
            queryset = queryset.filter(business_date__lte=end)
        if self.request.query_params.get("open") == "true":
            queryset = queryset.filter(
                clock_out_at__isnull=True, voided_at__isnull=True)
        return queryset.order_by("-clock_in_at", "-id")

    def _present(self, entry, http_status=status.HTTP_200_OK):
        return Response(TimeEntrySerializer(_entries().get(pk=entry.pk)).data, status=http_status)

    def _require_manage(self, request, entry):
        # The entry is visible to this user, so a missing right is an honest 403.
        if not can(request.user, "time.manage", entry.branch):
            raise PermissionDenied()

    def create(self, request):
        serializer = AddEntrySerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            entry = services.add_entry(
                user=data["user"], branch=data["branch"], clock_in_at=data["clock_in_at"],
                clock_out_at=data["clock_out_at"], reason=data["reason"], actor=request.user,
            )
        return self._present(entry, status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        entry = self.get_object()
        self._require_manage(request, entry)
        serializer = CorrectEntrySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            services.correct_entry(
                entry=entry, clock_in_at=data.get("clock_in_at"), clock_out_at=data.get("clock_out_at"),
                reason=data["reason"], actor=request.user,
            )
        return self._present(entry)

    @action(detail=True, methods=["post"], url_path="void")
    def void(self, request, public_id=None):
        entry = self.get_object()
        self._require_manage(request, entry)
        serializer = VoidEntrySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            services.void_entry(
                entry=entry, reason=serializer.validated_data["reason"], actor=request.user)
        return self._present(entry)


class TimesheetViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = TimesheetSerializer
    pagination_class = StandardPagination

    def get_permissions(self):
        if self.action == "create":
            return [requires("timesheet.approve")()]
        return [requires("time.view")()]

    def get_queryset(self):
        queryset = scoped(
            Timesheet.objects.select_related("user", "branch", "approved_by"),
            self.request.user, "time.view",
        )
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        person = uuid_param(self.request, "user")
        if person:
            queryset = queryset.filter(user__public_id=person)
        return queryset.order_by("-end_date", "-id")

    def create(self, request):
        serializer = ApproveTimesheetSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            sheet = services.approve_timesheet(
                user=data["user"], branch=data["branch"], start_date=data["start_date"],
                end_date=data["end_date"], actor=request.user,
            )
        fresh = Timesheet.objects.select_related(
            "user", "branch", "approved_by").get(pk=sheet.pk)
        return Response(TimesheetSerializer(fresh).data, status=status.HTTP_201_CREATED)


class StaffPayRateView(APIView):
    def get_permissions(self):
        if self.request.method == "POST":
            return [requires("payroll.manage", org_wide=True)()]
        return [requires("payroll.view", org_wide=True)()]

    def _target(self, request, public_id):
        return get_object_or_404(User, public_id=public_id, organization_id=request.user.organization_id)

    def get(self, request, public_id):
        target = self._target(request, public_id)
        rates = (
            PayRate.objects.filter(user=target).select_related("set_by")
            .order_by("-effective_from", "-id")[:100]
        )
        # Reading someone's pay is itself an auditable event.
        audit.record(
            action="pay_rates.viewed", actor=request.user, organization=target.organization,
            obj=target, summary=f"Pay history of {target.username} viewed",
        )
        return Response(PayRateSerializer(rates, many=True).data)

    def post(self, request, public_id):
        target = self._target(request, public_id)
        serializer = SetPayRateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            rate = services.set_pay_rate(
                user=target, kind=data["kind"], amount=data["amount"],
                effective_from=data["effective_from"], reason=data["reason"], actor=request.user,
                overtime_eligible=data["overtime_eligible"]
            )
        return Response(PayRateSerializer(rate).data, status=status.HTTP_201_CREATED)
