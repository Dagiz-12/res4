from rest_framework.permissions import BasePermission

from apps.tenancy.models import Branch

from .authz import can, holds_anywhere
from .catalog import PERMISSIONS


def _branch_of(obj):
    if isinstance(obj, Branch):
        return obj
    return getattr(obj, "branch", None)


def requires(codename, *, org_wide=False):
    """
    Build a DRF permission class for one permission codename.

      permission_classes = [requires("recipe.edit")]

    Default: the user must hold it somewhere, and for a single object it must
    cover that object's branch. org_wide=True: only organization-wide
    assignments count (for actions that affect the whole business).
    """
    if codename not in PERMISSIONS:
        # A typo would otherwise silently deny everyone, forever.
        raise ValueError(f"Unknown permission codename: {codename!r}")

    class _Requires(BasePermission):
        message = "You do not have permission to perform this action."

        def has_permission(self, request, view):
            if org_wide:
                return can(request.user, codename)
            return holds_anywhere(request.user, codename)

        def has_object_permission(self, request, view, obj):
            if org_wide:
                return can(request.user, codename)
            branch = _branch_of(obj)
            if branch is None:
                # Organization-level object (e.g. an ingredient). There is no branch
                # to check, and the view's queryset already limits it to the user's
                # organization.
                return holds_anywhere(request.user, codename)
            return can(request.user, codename, branch)

    _Requires.__name__ = f"Requires_{codename.replace('.', '_')}"
    return _Requires
