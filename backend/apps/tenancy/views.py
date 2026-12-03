from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from apps.accounts.authz import accessible_branches
from apps.accounts.permissions import requires

from .serializers import BranchSerializer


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
        serializer.save(organization=self.request.user.organization)
