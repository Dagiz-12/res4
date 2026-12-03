from zoneinfo import ZoneInfo

from rest_framework import serializers

from .models import Branch


class BranchSerializer(serializers.ModelSerializer):
    class Meta:
        model = Branch
        # `organization` is deliberately absent: the server sets it from the
        # logged-in user, so a client can never create data in someone else's
        # organization by sending the field (mass assignment).
        fields = ["public_id", "name", "code", "address",
                  "phone", "timezone", "is_active", "settings"]
        read_only_fields = ["public_id"]

    def validate_code(self, value):
        value = value.strip().upper()
        organization = self.context["request"].user.organization
        duplicates = Branch.objects.filter(
            organization=organization, code=value)
        if self.instance:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise serializers.ValidationError(
                "A branch with this code already exists.")
        return value

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except Exception:
            raise serializers.ValidationError(
                "Unknown timezone, e.g. Africa/Addis_Ababa.")
        return value
