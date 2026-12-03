from django.core.exceptions import ValidationError
from rest_framework import exceptions
from rest_framework.authentication import BaseAuthentication, get_authorization_header

from .models import User
from .tokens import TokenError, decode_access_token


class BearerAuthentication(BaseAuthentication):
    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != b"bearer":
            return None  # no credentials sent: permissions decide what happens next
        if len(parts) != 2:
            raise exceptions.AuthenticationFailed(
                "Invalid Authorization header.")
        try:
            payload = decode_access_token(parts[1].decode())
        except (TokenError, UnicodeError):
            raise exceptions.AuthenticationFailed("Invalid or expired token.")
        try:
            user = User.objects.select_related("organization").get(
                public_id=payload["sub"], is_active=True
            )
        except (User.DoesNotExist, ValidationError, ValueError):
            raise exceptions.AuthenticationFailed("Invalid or expired token.")
        return user, payload

    def authenticate_header(self, request):
        # Makes DRF answer 401 (not 403) when authentication is missing.
        return "Bearer"
