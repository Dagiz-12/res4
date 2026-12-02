from .models import Role, RoleAssignment, RolePermission
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class RestaurantUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (
        ("Restaurant", {"fields": ("organization", "phone")}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ("Restaurant", {"fields": ("organization", "phone")}),
    )
    list_display = ("username", "email", "organization", "is_active")


class RolePermissionInline(admin.TabularInline):
    model = RolePermission
    extra = 0


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "is_system")
    inlines = [RolePermissionInline]


@admin.register(RoleAssignment)
class RoleAssignmentAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "branch", "revoked_at")
    list_filter = ("role", "branch")
