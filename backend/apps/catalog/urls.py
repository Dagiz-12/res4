from rest_framework.routers import SimpleRouter, path

from .views import BranchPriceView, MenuItemViewSet

router = SimpleRouter()
router.register("menu-items", MenuItemViewSet, basename="menu-item")


urlpatterns = [
    path("menu-items/<uuid:public_id>/branch-price/",
         BranchPriceView.as_view(), name="menu-item-branch-price"),
] + router.urls
