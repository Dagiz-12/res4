import threading

import pytest
from django.core.exceptions import ValidationError
from django.db import connections

from apps.accounts.models import User
from apps.payroll import services
from apps.payroll.models import PayrollRun
from apps.tenancy.models import Organization

from .helpers import install_rules, set_salary, target_month


@pytest.mark.django_db(transaction=True)
def test_simultaneous_calculations_create_exactly_one_run():
    org = Organization.objects.create(name="Demo Group", slug="demo")

    def person(name):
        return User.objects.create_user(username=name, password="x-Strong-pass-1", organization=org)

    owner, chain, worker = person("owner"), person("chain"), person("worker")
    install_rules(org, owner)
    set_salary(worker, owner)
    year, month = target_month()

    workers = 4
    barrier = threading.Barrier(workers)
    outcomes, errors = [], []

    def run_it():
        try:
            barrier.wait()
            services.calculate_run(
                organization=org, year=year, month=month, actor=chain)
            outcomes.append("calculated")
        except ValidationError:
            outcomes.append("refused")
        except Exception as exc:
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run_it) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert sorted(outcomes) == ["calculated"] + ["refused"] * (workers - 1)
    assert PayrollRun.objects.count() == 1 and PayrollRun.objects.get().lines.count() == 1
