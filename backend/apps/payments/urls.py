from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import DrawerViewSet, OrderPaymentView, PaymentViewSet

router = SimpleRouter()
router.register("drawers", DrawerViewSet, basename="drawer")
router.register("payments", PaymentViewSet, basename="payment")

urlpatterns = [
    path("orders/<uuid:public_id>/payments/",
         OrderPaymentView.as_view(), name="order-payments"),
] + router.urls
