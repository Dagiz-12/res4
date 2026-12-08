from django.contrib import admin

from .models import Order, OrderEvent, OrderLine, Table
from .models import VoidRequest


@admin.register(Table)
class TableAdmin(admin.ModelAdmin):
    list_display = ("label", "branch", "seats", "is_active")
    list_filter = ("branch", "is_active")


class OrderLineInline(admin.TabularInline):
    model = OrderLine
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class OrderEventInline(OrderLineInline):
    model = OrderEvent


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    """Read-only: orders change only through the service layer."""

    list_display = ("number", "branch", "business_date",
                    "status", "channel", "total")
    list_filter = ("branch", "status", "channel", "business_date")
    inlines = [OrderLineInline, OrderEventInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(VoidRequest)
class VoidRequestAdmin(admin.ModelAdmin):
    list_display = ("created_at", "order", "line",
                    "status", "requested_by", "decided_by")
    list_filter = ("status",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
