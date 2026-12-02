from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import RoleAssignment


@transaction.atomic
def assign_role(*, user, role, branch=None):
    if user.organization_id != role.organization_id:
        raise ValidationError(
            "User and role belong to different organizations.")
    if branch is not None and branch.organization_id != role.organization_id:
        raise ValidationError("Branch belongs to a different organization.")
    return RoleAssignment.objects.create(user=user, role=role, branch=branch)


@transaction.atomic
def revoke_role(assignment):
    assignment.revoked_at = timezone.now()
    assignment.save(update_fields=["revoked_at", "updated_at"])
    return assignment
