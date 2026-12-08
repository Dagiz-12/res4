from django.urls import path

from .views import ItemPerformanceView, PriceSuggestionsView, SalesSummaryView

urlpatterns = [
    path("reports/sales-summary/", SalesSummaryView.as_view(),
         name="report-sales-summary"),
    path("reports/item-performance/", ItemPerformanceView.as_view(),
         name="report-item-performance"),
    path("reports/price-suggestions/", PriceSuggestionsView.as_view(),
         name="report-price-suggestions"),
]
