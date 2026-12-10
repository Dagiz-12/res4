import re

from .context import get_context
from .models import AuditEntry

SENSITIVE_WORDS = {
    "pin", "password", "passwd", "secret", "token", "authorization", "apikey",
    "salary", "wage", "wages",
}


def _is_sensitive(key):
    return bool(set(re.split(r"[^a-z0-9]+", str(key).lower())) & SENSITIVE_WORDS)


def _scrub(value):
    if isinstance(value, dict):
        return {
            key: "[redacted]" if _is_sensitive(key) else _scrub(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    return value


def snapshot(obj, fields):
    """The current values of `fields`; related objects are represented by their public_id."""
    data = {}
    for name in fields:
        value = getattr(obj, name)
        data[name] = value.public_id if hasattr(value, "public_id") else value
    return data


def diff(before, after):
    """(before, after) limited to what changed, or None if nothing did."""
    changed = [key for key in after if before.get(key) != after[key]]
    if not changed:
        return None
    return {key: before.get(key) for key in changed}, {key: after[key] for key in changed}


def record(
    *, action, actor=None, organization=None, branch=None, obj=None,
    object_type="", object_id="", summary="", before=None, after=None,
):
    """Write one audit entry. Call it inside the same transaction as the action."""
    if obj is not None:
        object_type = object_type or obj._meta.label_lower
        object_id = object_id or str(getattr(obj, "public_id", obj.pk))
    if organization is None:
        if branch is not None:
            organization = branch.organization
        elif actor is not None:
            organization = actor.organization
    context = get_context()
    return AuditEntry.objects.create(
        organization=organization, branch=branch, actor=actor, action=action,
        object_type=object_type, object_id=str(object_id), summary=summary[:255],
        before=_scrub(before), after=_scrub(after),
        ip=context.get("ip"), user_agent=context.get("user_agent", ""),
        request_id=context.get("request_id"),
    )
