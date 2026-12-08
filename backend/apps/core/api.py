from decimal import Decimal
import uuid
from contextlib import contextmanager

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers


@contextmanager
def domain_errors():
    """Services raise Django's ValidationError; the API must answer 400, not 500."""
    try:
        yield
    except DjangoValidationError as exc:
        raise serializers.ValidationError(exc.messages)


def uuid_param(request, name):
    """Read an optional ?name=<uuid> filter; a malformed value is a 400, not a crash."""
    value = request.query_params.get(name)
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        raise serializers.ValidationError({name: "Must be a valid UUID."})


def plain(value):
    """Make a report JSON-safe. DRF encodes a bare Decimal as a float, which must
    never happen to money, so Decimals (and UUIDs) become strings here."""
    if isinstance(value, (Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value
