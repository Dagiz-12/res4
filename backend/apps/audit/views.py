from rest_framework import mixins, viewsets

from apps.accounts.authz import branches_for, can
from apps.accounts.permissions import requires
from apps.core.api import uuid_param
from apps.core.pagination import LedgerCursorPagination

from .models import AuditEntry
from .serializers import AuditEntrySerializer


class AuditEntryViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = AuditEntrySerializer
    permission_classes = [requires("audit.view")]
    pagination_class = LedgerCursorPagination

    def get_queryset(self):
        user = self.request.user
        queryset = AuditEntry.objects.select_related("actor", "branch")
        if not user.is_superuser:
            queryset = queryset.filter(organization_id=user.organization_id)
            if not can(user, "audit.view"):
                # Branch-level reviewers see their branches only, never organization-wide entries.
                queryset = queryset.filter(
                    branch__in=branches_for(user, "audit.view"))
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        for param, lookup in (("action", "action"), ("actor", "actor__username"), ("object_id", "object_id")):
            value = self.request.query_params.get(param)
            if value:
                queryset = queryset.filter(**{lookup: value[:64]})
        return queryset
