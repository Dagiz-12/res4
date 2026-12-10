from datetime import date

from django.db.models import Count, Prefetch, Sum
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authz import branches_for, can
from apps.accounts.permissions import requires
from apps.audit import services as audit
from apps.core.api import domain_errors, plain, uuid_param
from apps.core.pagination import StandardPagination

from . import reports, services
from .models import PayrollLine, PayrollRun, RuleKind, RuleSet, RunStatus
from .serializers import (
    CalculateRunSerializer, CreateRuleSetSerializer, DiscardRunSerializer, PayrollRunDetailSerializer,
    PayrollRunSerializer, PayslipSerializer, RuleSetSerializer,
)


class RuleSetView(APIView):
    def get_permissions(self):
        if self.request.method == "POST":
            return [requires("payroll.manage", org_wide=True)()]
        return [requires("payroll.view", org_wide=True)()]

    def get(self, request):
        queryset = RuleSet.objects.filter(
            organization_id=request.user.organization_id).select_related("set_by")
        kind = request.query_params.get("kind")
        if kind:
            if kind not in RuleKind.values:
                raise serializers.ValidationError(
                    {"kind": "Unknown kind of rules."})
            queryset = queryset.filter(kind=kind)
        return Response(RuleSetSerializer(queryset.order_by("kind", "-effective_from", "-id")[:200], many=True).data)

    def post(self, request):
        serializer = CreateRuleSetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            row = services.set_rules(
                organization=request.user.organization, kind=data["kind"],
                effective_from=data["effective_from"], rules=data["rules"], note=data["note"],
                actor=request.user,
            )
        return Response(RuleSetSerializer(row).data, status=status.HTTP_201_CREATED)


def _runs(user):
    return (
        PayrollRun.objects.filter(organization_id=user.organization_id)
        .select_related("calculated_by", "approved_by", "discarded_by")
        .annotate(
            n_people=Count("lines"), sum_gross=Sum("lines__gross_pay"),
            sum_net=Sum("lines__net_pay"), sum_cost=Sum("lines__employer_cost"),
        )
    )


class PayrollRunViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    serializer_class = PayrollRunSerializer
    pagination_class = StandardPagination

    def get_permissions(self):
        if self.action in ("create", "discard"):
            return [requires("payroll.manage", org_wide=True)()]
        if self.action == "approve":
            return [requires("payroll.approve", org_wide=True)()]
        return [requires("payroll.view", org_wide=True)()]

    def get_queryset(self):
        return _runs(self.request.user).order_by("-year", "-month", "-id")

    def _detail(self, run, http_status=status.HTTP_200_OK):
        fresh = _runs(self.request.user).prefetch_related(
            Prefetch("lines", queryset=PayrollLine.objects.select_related(
                "user").order_by("user__username", "id"))
        ).get(pk=run.pk)
        return Response(PayrollRunDetailSerializer(fresh).data, status=http_status)

    def retrieve(self, request, *args, **kwargs):
        run = self.get_object()
        # Reading everyone's pay is itself an auditable event.
        audit.record(
            action="payroll_run.viewed", actor=request.user, organization=run.organization, obj=run,
            summary=f"Payroll run for {run.year}-{run.month:02d} viewed",
        )
        return self._detail(run)

    def create(self, request):
        serializer = CalculateRunSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            run = services.calculate_run(
                organization=request.user.organization, year=data["year"], month=data["month"],
                actor=request.user,
            )
        return self._detail(run, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="approve")
    def approve(self, request, public_id=None):
        run = self.get_object()
        with domain_errors():
            services.approve_run(run=run, actor=request.user)
        return self._detail(run)

    @action(detail=True, methods=["post"], url_path="discard")
    def discard(self, request, public_id=None):
        run = self.get_object()
        serializer = DiscardRunSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            services.discard_run(
                run=run, reason=serializer.validated_data["reason"], actor=request.user)
        return self._detail(run)


class MyPayslipsView(ListAPIView):
    serializer_class = PayslipSerializer
    permission_classes = [requires("payslip.view_own")]
    pagination_class = StandardPagination

    def get_queryset(self):
        # Only your own lines, and only from runs a second person has approved.
        return (
            PayrollLine.objects.filter(
                user=self.request.user, run__status=RunStatus.APPROVED)
            .select_related("run")
            .order_by("-run__year", "-run__month", "-id")
        )


def _month_param(request):
    raw = request.query_params.get("month")
    try:
        year_text, month_text = raw.split("-")
        year, month = int(year_text), int(month_text)
        date(year, month, 1)
    except (AttributeError, ValueError):
        raise serializers.ValidationError({"month": "Use the format YYYY-MM."})
    return year, month


class LaborCostView(APIView):
    """Branch totals only: labor cost %, prime cost, sales per labor hour. Never individuals."""

    permission_classes = [requires("analytics.view")]

    def get(self, request):
        branch_id = uuid_param(request, "branch")
        if not branch_id:
            raise serializers.ValidationError(
                {"branch": "This query parameter is required."})
        branch = branches_for(request.user, "analytics.view").filter(
            public_id=branch_id).first()
        if branch is None:
            raise NotFound()
        if not can(request.user, "cost.view", branch):
            raise PermissionDenied(
                "Labor cost is built from costs, which you may not see.")
        year, month = _month_param(request)
        return Response(plain(reports.labor_cost(branch, year, month)))
