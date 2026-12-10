from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("payroll/runs", views.PayrollRunViewSet,
                basename="payroll-run")

urlpatterns = [
    path("payroll/rules/", views.RuleSetView.as_view(), name="payroll-rules"),
    path("me/payslips/", views.MyPayslipsView.as_view(), name="my-payslips"),
    path("reports/labor-cost/", views.LaborCostView.as_view(),
         name="report-labor-cost"),
] + router.urls
