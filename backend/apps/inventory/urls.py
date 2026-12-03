from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("ingredients", views.IngredientViewSet, basename="ingredient")

urlpatterns = [
    path("stock/", views.StockLevelView.as_view(), name="stock-list"),
    path("stock/movements/", views.MovementListView.as_view(),
         name="stock-movements"),
    path("stock/receive/", views.ReceiveStockView.as_view(), name="stock-receive"),
] + router.urls
