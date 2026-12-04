from datetime import timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

DEFAULT_CUTOFF_HOUR = 4


def business_date(branch, moment=None):
    """The trading day a moment belongs to.

    Everything is stored in UTC. This converts to the branch's own clock, then
    shifts back by the cutoff so a restaurant open past midnight still counts
    1 a.m. sales toward the day that started the evening before.
    """
    moment = moment or timezone.now()
    cutoff = int(branch.settings.get(
        "business_day_starts_hour", DEFAULT_CUTOFF_HOUR))
    local = moment.astimezone(ZoneInfo(branch.timezone))
    return (local - timedelta(hours=cutoff)).date()
