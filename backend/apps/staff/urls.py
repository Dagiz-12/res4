from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("time/entries", views.TimeEntryViewSet, basename="time-entry")
router.register("timesheets", views.TimesheetViewSet, basename="timesheet")

urlpatterns = [
    path("time/clock-in/", views.ClockInView.as_view(), name="clock-in"),
    path("time/clock-out/", views.ClockOutView.as_view(), name="clock-out"),
    path("time/me/", views.MyTimeView.as_view(), name="time-me"),
    path("staff/<uuid:public_id>/pay-rates/",
         views.StaffPayRateView.as_view(), name="staff-pay-rates"),
] + router.urls
