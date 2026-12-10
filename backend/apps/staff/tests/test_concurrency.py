import threading

import pytest
from django.core.exceptions import ValidationError
from django.db import connections

from apps.accounts.models import User
from apps.staff import services
from apps.staff.models import TimeEntry
from apps.tenancy.models import Branch, Organization


@pytest.mark.django_db(transaction=True)
def test_a_frantically_tapped_clock_in_button_creates_one_entry():
    org = Organization.objects.create(name="Demo Group", slug="demo")
    branch = Branch.objects.create(organization=org, name="Main", code="MAIN")
    user = User.objects.create_user(
        username="abel", password="x-Strong-pass-1", organization=org)

    workers = 5
    barrier = threading.Barrier(workers)
    outcomes, errors = [], []

    def worker():
        try:
            barrier.wait()
            services.clock_in(user=user, branch=branch)
            outcomes.append("in")
        except ValidationError:
            outcomes.append("refused")
        except Exception as exc:
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert sorted(outcomes) == ["in"] + ["refused"] * (workers - 1)
    assert TimeEntry.objects.count() == 1
