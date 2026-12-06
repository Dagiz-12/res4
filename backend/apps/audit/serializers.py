from rest_framework import serializers

from .models import AuditEntry


class AuditEntrySerializer(serializers.ModelSerializer):
    actor = serializers.SlugRelatedField(slug_field="username", read_only=True)
    branch = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)

    class Meta:
        model = AuditEntry
        fields = [
            "public_id", "created_at", "action", "summary", "actor", "branch",
            "object_type", "object_id", "before", "after", "ip", "request_id",
        ]
