from datetime import datetime, timezone as dt_timezone
from datetime import date


import pytest

from apps.tenancy.business_day import business_date, business_day_bounds


def utc(*args):
    return datetime(*args, tzinfo=dt_timezone.utc)


@pytest.mark.django_db
def test_a_late_night_sale_counts_toward_the_previous_day(main):
    # Addis Ababa is UTC+3: 22:30 UTC is 01:30 the next morning locally.
    assert str(business_date(main, utc(2026, 12, 4, 22, 30))) == "2026-12-04"


@pytest.mark.django_db
def test_the_new_day_starts_at_the_cutoff_hour(main):
    assert str(business_date(main, utc(2026, 12, 5, 0, 59))
               ) == "2026-12-04"  # 03:59 local
    assert str(business_date(main, utc(2026, 12, 5, 1, 0))
               ) == "2026-12-05"    # 04:00 local


@pytest.mark.django_db
def test_the_cutoff_is_a_per_branch_setting(main):
    main.settings = {"business_day_starts_hour": 0}
    assert str(business_date(main, utc(2026, 12, 4, 22, 30))) == "2026-12-05"


@pytest.mark.django_db
def test_bounds_cover_whole_trading_days_in_utc(main):
    # Addis Ababa is UTC+3 and the day starts at 04:00 local, which is 01:00 UTC.
    start, end = business_day_bounds(
        main, date(2026, 12, 5), date(2026, 12, 5))
    assert start == utc(2026, 12, 5, 1, 0) and end == utc(2026, 12, 6, 1, 0)


@pytest.mark.django_db
def test_bounds_follow_the_branch_cutoff_and_span_several_days(main):
    main.settings = {"business_day_starts_hour": 0}
    start, end = business_day_bounds(
        main, date(2026, 12, 5), date(2026, 12, 7))
    assert start == utc(2026, 12, 4, 21, 0) and end == utc(2026, 12, 7, 21, 0)
