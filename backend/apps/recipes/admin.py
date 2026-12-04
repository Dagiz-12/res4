from django.contrib import admin

from .models import Recipe, RecipeLine


class RecipeLineInline(admin.TabularInline):
    model = RecipeLine
    extra = 0

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Recipe)
class RecipeAdmin(admin.ModelAdmin):
    list_display = ("menu_item", "version", "yield_portions",
                    "created_by", "created_at")
    inlines = [RecipeLineInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
