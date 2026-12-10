from decimal import Decimal
import uuid
from contextlib import contextmanager
from datetime import date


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


def date_range(request, max_days=366):
    """Validate ?from=YYYY-MM-DD&to=YYYY-MM-DD and return (start, end)."""

    def parse(name):
        raw = request.query_params.get(name)
        if not raw:
            raise serializers.ValidationError(
                {name: "This query parameter is required (YYYY-MM-DD)."})
        try:
            return date.fromisoformat(raw)
        except ValueError:
            raise serializers.ValidationError(
                {name: "Use the format YYYY-MM-DD."})

    start, end = parse("from"), parse("to")
    if end < start:
        raise serializers.ValidationError({"to": "Must not be before 'from'."})
    if (end - start).days > max_days:
        raise serializers.ValidationError(
            {"to": f"A report can cover at most {max_days + 1} days."})
    return start, end
