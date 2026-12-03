from rest_framework import serializers

from .models import User


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    # Never trim passwords. The length cap stops someone from sending a
    # megabyte "password" to make the server spend CPU hashing it.
    password = serializers.CharField(max_length=128, trim_whitespace=False)


class UserSerializer(serializers.ModelSerializer):
    organization = serializers.SlugRelatedField(
        slug_field="public_id", read_only=True)

    class Meta:
        model = User
        fields = [
            "public_id", "username", "first_name", "last_name",
            "email", "phone", "organization",
        ]
        read_only_fields = fields
