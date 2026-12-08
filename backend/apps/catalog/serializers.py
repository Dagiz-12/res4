from apps.tenancy.models import Branch
from apps.accounts.authz import branches_for
from decimal import Decimal

from rest_framework import serializers

from .models import Category, MenuItem


class MenuItemSerializer(serializers.ModelSerializer):
    category = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Category.objects.none()
    )

    class Meta:
        model = MenuItem
        fields = ["public_id", "name", "description",
                  "category", "base_price", "is_active"]
        read_only_fields = ["public_id"]
        extra_kwargs = {"base_price": {"min_value": Decimal("0")}}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = self.context["request"].user
        self.fields["category"].queryset = Category.objects.filter(
            organization_id=user.organization_id
        )

    def validate_name(self, value):
        value = value.strip()
        duplicates = MenuItem.objects.filter(
            organization=self.context["request"].user.organization, name__iexact=value
        )
        if self.instance:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise serializers.ValidationError(
                "A menu item with this name already exists.")
        return value


class BranchPriceSerializer(serializers.Serializer):
    branch = serializers.SlugRelatedField(
        slug_field="public_id", queryset=Branch.objects.none())
    price = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0"))
    expected_current_price = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0")
    )
    reason = serializers.CharField(max_length=255)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = branches_for(
            self.context["request"].user, "menu.edit")
