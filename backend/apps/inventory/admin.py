from django.contrib import admin

from .models import BranchStock, Ingredient, StockMovement, StockCount, StockCountLine


class ReadOnlyAdmin(admin.ModelAdmin):
    """Stock changes go through services.py so the ledger stays correct."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Ingredient)
class IngredientAdmin(admin.ModelAdmin):
    list_display = ("name", "base_unit", "category",
                    "organization", "is_active")
    list_filter = ("organization", "base_unit", "is_active")
    search_fields = ("name",)


@admin.register(BranchStock)
class BranchStockAdmin(ReadOnlyAdmin):
    list_display = ("branch", "ingredient", "quantity",
                    "avg_cost", "reorder_level")
    list_filter = ("branch",)


@admin.register(StockMovement)
class StockMovementAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "branch", "ingredient",
                    "movement_type", "quantity_delta", "balance_after")
    list_filter = ("branch", "movement_type")
    date_hierarchy = "created_at"


class StockCountLineInline(admin.TabularInline):
    model = StockCountLine
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(StockCount)
class StockCountAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "branch", "status",
                    "started_by", "posted_by", "posted_at")
    list_filter = ("branch", "status")
    inlines = [StockCountLineInline]
