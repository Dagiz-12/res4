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
