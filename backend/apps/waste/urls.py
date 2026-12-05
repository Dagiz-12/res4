from rest_framework.routers import SimpleRouter

from .views import WasteViewSet

router = SimpleRouter()
router.register("waste", WasteViewSet, basename="waste")

urlpatterns = router.urls
