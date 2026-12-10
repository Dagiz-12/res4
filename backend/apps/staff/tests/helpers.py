from datetime import timedelta

from django.utils import timezone

from apps.staff import services


def shift(days_ago, start_hour=6, hours=8):
    """A past shift in UTC. 06:00 to 14:00 UTC is 09:00 to 17:00 in Addis Ababa, so the
    shift always belongs to the same trading day as its UTC date."""
    start = timezone.now().replace(hour=start_hour, minute=0, second=0,
                                   microsecond=0) - timedelta(days=days_ago)
    return start, start + timedelta(hours=hours)


def add_shift(user, branch, actor, days_ago=3, **kwargs):
    start, end = shift(days_ago, **kwargs)
    return services.add_entry(
        user=user, branch=branch, clock_in_at=start, clock_out_at=end,
        reason="Forgot to clock", actor=actor,
    )
