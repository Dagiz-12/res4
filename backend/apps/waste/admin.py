from django.contrib import admin

from .models import WasteRecord


@admin.register(WasteRecord)
class WasteRecordAdmin(admin.ModelAdmin):
    list_display = ("created_at", "branch", "ingredient",
                    "quantity", "reason", "cost_total", "needs_review")
    list_filter = ("branch", "reason", "needs_review")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
