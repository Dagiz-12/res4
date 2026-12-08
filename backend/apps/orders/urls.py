from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import OrderViewSet, TableListView, VoidRequestViewSet


router = SimpleRouter()
router.register("orders", OrderViewSet, basename="order")
router.register("void-requests", VoidRequestViewSet, basename="void-request")

urlpatterns = [path("tables/", TableListView.as_view(),
                    name="table-list")] + router.urls
