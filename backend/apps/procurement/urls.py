from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("suppliers", views.SupplierViewSet, basename="supplier")
router.register("supplier-items", views.SupplierItemViewSet,
                basename="supplier-item")
router.register("purchase-orders", views.PurchaseOrderViewSet,
                basename="purchase-order")
router.register("goods-receipts", views.GoodsReceiptViewSet,
                basename="goods-receipt")

urlpatterns = [
    path("reports/price-drift/", views.PriceDriftView.as_view(),
         name="report-price-drift"),
    path("reports/best-prices/", views.BestPricesView.as_view(),
         name="report-best-prices"),
    path("reports/supplier-scorecards/", views.SupplierScorecardView.as_view(),
         name="report-supplier-scorecards"),
] + router.urls
