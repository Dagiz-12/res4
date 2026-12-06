from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import RoleAssignment

from .defaults import DEFAULT_ROLES
from .models import Role, RolePermission
from apps.audit import services as audit


@transaction.atomic
def assign_role(*, user, role, branch=None, actor=None):
    if user.organization_id != role.organization_id:
        raise ValidationError(
            "User and role belong to different organizations.")
    if branch is not None and branch.organization_id != role.organization_id:
        raise ValidationError("Branch belongs to a different organization.")
    assignment = RoleAssignment.objects.create(
        user=user, role=role, branch=branch)
    audit.record(
        action="role.assigned", actor=actor, organization=role.organization, branch=branch,
        obj=user, summary=f"{role.name} granted to {user.username} ({branch.name if branch else 'all branches'})",
        after={"role": role.name, "branch": branch.code if branch else None},
    )
    return assignment


@transaction.atomic
def revoke_role(assignment, actor=None):
    assignment.revoked_at = timezone.now()
    assignment.save(update_fields=["revoked_at", "updated_at"])
    role, branch, user = assignment.role, assignment.branch, assignment.user
    audit.record(
        action="role.revoked", actor=actor, organization=role.organization, branch=branch,
        obj=user, summary=f"{role.name} removed from {user.username}",
        before={"role": role.name, "branch": branch.code if branch else None},
    )
    return assignment


@transaction.atomic
def seed_default_roles(organization):
    """Create any missing default roles and permissions. Safe to re-run.

    Re-running re-adds a default permission that an owner deliberately removed,
    so use it when setting up an organization, not as routine maintenance.
    """
    roles = {}
    for name, spec in DEFAULT_ROLES.items():
        role, _ = Role.objects.get_or_create(
            organization=organization,
            name=name,
            defaults={"description": spec["description"], "is_system": True},
        )
        existing = set(role.permissions.values_list("codename", flat=True))
        missing = sorted(set(spec["permissions"]) - existing)
        RolePermission.objects.bulk_create(
            [RolePermission(role=role, codename=code) for code in missing]
        )
        roles[name] = role
    return roles
