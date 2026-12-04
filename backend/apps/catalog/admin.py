from django.contrib import admin

from .models import BranchMenuItem, Category, MenuItem


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "sort_order", "is_active")


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "base_price",
                    "organization", "is_active")
    list_filter = ("organization", "category", "is_active")
    search_fields = ("name",)


@admin.register(BranchMenuItem)
class BranchMenuItemAdmin(admin.ModelAdmin):
    list_display = ("menu_item", "branch", "price", "is_available")
    list_filter = ("branch",)
