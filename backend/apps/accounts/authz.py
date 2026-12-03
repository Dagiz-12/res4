from django.db.models import Q

from apps.tenancy.models import Branch

from .models import RoleAssignment


def _active_assignments(user):
    # Defense in depth: even if a bad row existed, a role from another
    # organization can never grant anything to this user.
    return RoleAssignment.objects.filter(
        user=user,
        revoked_at__isnull=True,
        role__organization_id=user.organization_id,
    )


def _usable(user):
    return bool(user and user.is_authenticated and user.is_active)


def can(user, codename, branch=None):
    """
    branch=None   -> organization-level check: only org-wide assignments count.
    branch=<Branch> -> allowed by an org-wide assignment OR one for that branch.
    """
    if not _usable(user):
        return False
    if user.is_superuser:
        return True
    if user.organization_id is None:
        return False
    if branch is not None and branch.organization_id != user.organization_id:
        return False

    assignments = _active_assignments(user).filter(
        role__permissions__codename=codename
    )
    if branch is None:
        assignments = assignments.filter(branch__isnull=True)
    else:
        assignments = assignments.filter(
            Q(branch__isnull=True) | Q(branch_id=branch.id))
    return assignments.exists()


def holds_anywhere(user, codename):
    """Coarse gate: does the user hold this permission at ANY scope?"""
    if not _usable(user):
        return False
    if user.is_superuser:
        return True
    if user.organization_id is None:
        return False
    return _active_assignments(user).filter(role__permissions__codename=codename).exists()


def _branches_from(user, assignments):
    organization_branches = Branch.objects.filter(
        organization_id=user.organization_id)
    if assignments.filter(branch__isnull=True).exists():
        return organization_branches
    return organization_branches.filter(
        id__in=assignments.filter(branch__isnull=False).values("branch_id")
    )


def branches_for(user, codename):
    """Branches where the user holds `codename`."""
    if not _usable(user):
        return Branch.objects.none()
    if user.is_superuser:
        return Branch.objects.all()
    if user.organization_id is None:
        return Branch.objects.none()
    return _branches_from(user, _active_assignments(user).filter(role__permissions__codename=codename))


def accessible_branches(user):
    """Branches where the user holds ANY active role. Used for branch pickers."""
    if not _usable(user):
        return Branch.objects.none()
    if user.is_superuser:
        return Branch.objects.all()
    if user.organization_id is None:
        return Branch.objects.none()
    return _branches_from(user, _active_assignments(user))


def branch_ids_for(user, codename):
    return set(branches_for(user, codename).values_list("id", flat=True))
