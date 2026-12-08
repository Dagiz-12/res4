from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import DrawerViewSet, OrderPaymentView, OrderRefundView, PaymentViewSet, RefundViewSet

router = SimpleRouter()
router.register("drawers", DrawerViewSet, basename="drawer")
router.register("payments", PaymentViewSet, basename="payment")
router.register("refunds", RefundViewSet, basename="refund")

urlpatterns = [
    path("orders/<uuid:public_id>/payments/",
         OrderPaymentView.as_view(), name="order-payments"),
    path("orders/<uuid:public_id>/refunds/",
         OrderRefundView.as_view(), name="order-refunds")
] + router.urls
