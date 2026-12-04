from rest_framework.routers import SimpleRouter

from .views import MenuItemViewSet

router = SimpleRouter()
router.register("menu-items", MenuItemViewSet, basename="menu-item")

urlpatterns = router.urls
