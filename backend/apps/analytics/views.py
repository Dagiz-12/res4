from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authz import can
from apps.accounts.permissions import requires
from apps.core.api import plain

from rest_framework.exceptions import PermissionDenied
from .pricing import price_suggestions

from .params import report_request
from .reports import (
    ITEM_COST_KEYS, ITEM_TOTAL_COST_KEYS, SALES_COST_KEYS, item_performance, sales_summary,
)


class SalesSummaryView(APIView):
    permission_classes = [requires("analytics.view")]

    def get(self, request):
        branch, start, end = report_request(request)
        report = sales_summary(branch, start, end)
        if not can(request.user, "cost.view", branch):
            for row in [*report["days"], report["totals"]]:
                for key in SALES_COST_KEYS:
                    row.pop(key, None)
        return Response(plain({"branch": branch.public_id, "from": start, "to": end, **report}))


class ItemPerformanceView(APIView):
    permission_classes = [requires("analytics.view")]

    def get(self, request):
        branch, start, end = report_request(request)
        report = item_performance(branch, start, end)
        if not can(request.user, "cost.view", branch):
            for row in report["items"]:
                for key in ITEM_COST_KEYS:
                    row.pop(key, None)
            for key in ITEM_TOTAL_COST_KEYS:
                report["totals"].pop(key, None)
            report.pop("menu_engineering")  # derived from costs
            report.pop("target_food_cost_pct")
        return Response(plain({"branch": branch.public_id, "from": start, "to": end, **report}))


class PriceSuggestionsView(APIView):
    permission_classes = [requires("analytics.view")]

    def get(self, request):
        branch, start, end = report_request(request)
        # Unlike the other reports this one cannot be shown "without costs": the advice IS the costs.
        if not can(request.user, "cost.view", branch):
            raise PermissionDenied(
                "Price suggestions are built from costs, which you may not see.")
        report = price_suggestions(
            branch, start, end, include_ok=request.query_params.get("include_ok") == "true")
        return Response(plain({"branch": branch.public_id, "from": start, "to": end, **report}))
