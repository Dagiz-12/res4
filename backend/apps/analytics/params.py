from datetime import date

from rest_framework.exceptions import NotFound, ValidationError

from apps.accounts.authz import branches_for
from apps.core.api import uuid_param


def _day(request, name):
    raw = request.query_params.get(name)
    if not raw:
        raise ValidationError(
            {name: "This query parameter is required (YYYY-MM-DD)."})
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValidationError({name: "Use the format YYYY-MM-DD."})


def report_request(request):
    """Validate ?branch=&from=&to= and return (branch, start, end).
    A branch the user may not analyze does not exist for them (404)."""
    branch_id = uuid_param(request, "branch")
    if not branch_id:
        raise ValidationError({"branch": "This query parameter is required."})
    branch = branches_for(request.user, "analytics.view").filter(
        public_id=branch_id).first()
    if branch is None:
        raise NotFound()
    start, end = _day(request, "from"), _day(request, "to")
    if end < start:
        raise ValidationError({"to": "Must not be before 'from'."})
    if (end - start).days > 366:
        raise ValidationError({"to": "A report can cover at most 367 days."})
    return branch, start, end
