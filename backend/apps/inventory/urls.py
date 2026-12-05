from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("ingredients", views.IngredientViewSet, basename="ingredient")
router.register("stock/counts", views.StockCountViewSet,
                basename="stock-count")

urlpatterns = [
    path("stock/", views.StockLevelView.as_view(), name="stock-list"),
    path("stock/movements/", views.MovementListView.as_view(),
         name="stock-movements"),
    path("stock/receive/", views.ReceiveStockView.as_view(), name="stock-receive"),
    path("reports/stock-variance/", views.StockVarianceReportView.as_view(),
         name="report-stock-variance"),
] + router.urls
