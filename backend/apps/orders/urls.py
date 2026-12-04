from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import OrderViewSet, TableListView

router = SimpleRouter()
router.register("orders", OrderViewSet, basename="order")

urlpatterns = [path("tables/", TableListView.as_view(),
                    name="table-list")] + router.urls
