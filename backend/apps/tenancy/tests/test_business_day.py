from datetime import datetime, timezone as dt_timezone

import pytest

from apps.tenancy.business_day import business_date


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
