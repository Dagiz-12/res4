from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from apps.accounts.authz import accessible_branches
from apps.accounts.permissions import requires
from apps.audit import services as audit

from .serializers import BranchSerializer

BRANCH_FIELDS = ["name", "code", "address",
                 "phone", "timezone", "is_active", "settings"]


class BranchViewSet(viewsets.ModelViewSet):
    serializer_class = BranchSerializer
    lookup_field = "public_id"
    # No PUT (PATCH is enough) and no DELETE: branches have history, so we
    # deactivate them with is_active=False instead.
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        # Rule 1: start from what this user may see, never Branch.objects.all().
        return accessible_branches(self.request.user).order_by("name")

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated()]
        return [requires("org.manage", org_wide=True)()]

    def perform_create(self, serializer):
        branch = serializer.save(organization=self.request.user.organization)
        audit.record(
            action="branch.created", actor=self.request.user, branch=branch, obj=branch,
            summary=f"Branch {branch.name} created", after=audit.snapshot(branch, BRANCH_FIELDS),
        )

    def perform_update(self, serializer):
        # before save() mutates it
        before = audit.snapshot(serializer.instance, BRANCH_FIELDS)
        branch = serializer.save()
        changes = audit.diff(before, audit.snapshot(branch, BRANCH_FIELDS))
        if changes:
            audit.record(
                action="branch.updated", actor=self.request.user, branch=branch, obj=branch,
                summary=f"Branch {branch.name} updated", before=changes[0], after=changes[1],
            )
