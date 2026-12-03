from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, PublicIDModel, TimeStampedModel

from .catalog import PERMISSIONS


class User(PublicIDModel, TimeStampedModel, AbstractUser):
    organization = models.ForeignKey(
        "tenancy.Organization",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="users",
    )
    email = models.EmailField(unique=True, null=True, blank=True)
    phone = models.CharField(max_length=30, blank=True)

    def save(self, *args, **kwargs):
        if not self.email:
            self.email = None
        super().save(*args, **kwargs)

    def __str__(self):
        return self.get_full_name() or self.username


def validate_permission_codename(value):
    if value not in PERMISSIONS:
        raise ValidationError(f"Unknown permission: {value}")


class Role(BaseModel):
    organization = models.ForeignKey(
        "tenancy.Organization", on_delete=models.PROTECT, related_name="roles"
    )
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=255, blank=True)
    is_system = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"], name="uniq_role_name_per_org"
            ),
        ]

    def __str__(self):
        return self.name


class RolePermission(models.Model):
    role = models.ForeignKey(
        Role, on_delete=models.CASCADE, related_name="permissions")
    codename = models.CharField(max_length=100, validators=[
                                validate_permission_codename])

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["role", "codename"], name="uniq_permission_per_role"
            ),
        ]

    def __str__(self):
        return f"{self.role}: {self.codename}"


class RoleAssignment(BaseModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="role_assignments"
    )
    role = models.ForeignKey(
        Role, on_delete=models.PROTECT, related_name="assignments")
    # NULL branch means the role applies to the whole organization.
    branch = models.ForeignKey(
        "tenancy.Branch", null=True, blank=True, on_delete=models.PROTECT,
        related_name="role_assignments",
    )
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "role", "branch"],
                condition=Q(revoked_at__isnull=True, branch__isnull=False),
                name="uniq_active_branch_assignment",
            ),
            models.UniqueConstraint(
                fields=["user", "role"],
                condition=Q(revoked_at__isnull=True, branch__isnull=True),
                name="uniq_active_org_assignment",
            ),
        ]

    def __str__(self):
        scope = self.branch.code if self.branch_id else "ALL"
        return f"{self.user} - {self.role} @ {scope}"


class RefreshToken(TimeStampedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="refresh_tokens"
    )
    # One login = one family. Rotation keeps the family; reuse revokes it.
    family = models.UUIDField(db_index=True)
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)  # set when rotated
    revoked_at = models.DateTimeField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    def __str__(self):
        return f"{self.user} ({self.family})"
