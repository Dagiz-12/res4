from django.urls import path

from .views import ItemPerformanceView, SalesSummaryView

urlpatterns = [
    path("reports/sales-summary/", SalesSummaryView.as_view(),
         name="report-sales-summary"),
    path("reports/item-performance/", ItemPerformanceView.as_view(),
         name="report-item-performance"),
]
