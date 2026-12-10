from django.contrib import admin

from .models import Timesheet, TimeEntry

# PayRate is intentionally absent: a model that is not in the admin cannot be
# browsed by anyone with a staff login.


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(TimeEntry)
class TimeEntryAdmin(ReadOnlyAdmin):
    list_display = ("user", "branch", "clock_in_at",
                    "clock_out_at", "source", "edited", "voided_at")
    list_filter = ("branch", "source", "edited")


@admin.register(Timesheet)
class TimesheetAdmin(ReadOnlyAdmin):
    list_display = ("user", "branch", "start_date",
                    "end_date", "total_minutes", "approved_by")
    list_filter = ("branch",)
