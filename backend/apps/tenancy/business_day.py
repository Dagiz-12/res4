from datetime import datetime, time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.utils import timezone

DEFAULT_CUTOFF_HOUR = 4


def _cutoff_hour(branch):
    return int(branch.settings.get("business_day_starts_hour", DEFAULT_CUTOFF_HOUR))


def business_date(branch, moment=None):
    """The trading day a moment belongs to (see the cutoff rule above)."""
    moment = moment or timezone.now()
    local = moment.astimezone(ZoneInfo(branch.timezone))
    return (local - timedelta(hours=_cutoff_hour(branch))).date()


def business_day_bounds(branch, start_date, end_date):
    """UTC [start, end) covering whole trading days start_date..end_date, inclusive."""
    tz = ZoneInfo(branch.timezone)
    cutoff = time(_cutoff_hour(branch))
    start = datetime.combine(start_date, cutoff, tzinfo=tz)
    end = datetime.combine(end_date + timedelta(days=1), cutoff, tzinfo=tz)
    return start.astimezone(dt_timezone.utc), end.astimezone(dt_timezone.utc)
