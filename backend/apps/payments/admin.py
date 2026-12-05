from django.contrib import admin

from .models import DrawerSession, Payment


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "branch", "order",
                    "method", "amount", "received_by")
    list_filter = ("branch", "method", "business_date")


@admin.register(DrawerSession)
class DrawerSessionAdmin(ReadOnlyAdmin):
    list_display = ("branch", "cashier", "created_at", "closed_at",
                    "expected_cash", "counted_cash", "variance")
    list_filter = ("branch",)
