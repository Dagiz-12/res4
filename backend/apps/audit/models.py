from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models

from apps.core.models import AppendOnlyModel, PublicIDModel


class AuditEntry(PublicIDModel, AppendOnlyModel):
    organization = models.ForeignKey(
        "tenancy.Organization", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    branch = models.ForeignKey(
        "tenancy.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    actor = models.ForeignKey(  # who did it; empty for the system or an unauthenticated attempt
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    action = models.CharField(max_length=60)          # "waste.reviewed"
    object_type = models.CharField(
        max_length=60, blank=True)  # "waste.wasterecord"
    object_id = models.CharField(max_length=64, blank=True)    # its public_id
    summary = models.CharField(max_length=255, blank=True)
    # The encoder turns Decimal, UUID and dates into strings, so money stays exact.
    before = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    after = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    request_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["organization", "created_at"], name="audit_org_time"),
            models.Index(fields=["object_type", "object_id"],
                         name="audit_object"),
            models.Index(fields=["actor", "created_at"],
                         name="audit_actor_time"),
        ]

    def __str__(self):
        return f"{self.action} by {self.actor_id}"
