import io
import os
import subprocess
import sys

import pytest
from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.db import models


@pytest.mark.django_db
def test_models_and_migrations_are_in_sync():
    # Fails when a model was changed without running makemigrations.
    out = io.StringIO()
    try:
        call_command("makemigrations", "--check", "--dry-run",
                     verbosity=3, stdout=out, stderr=out)
    except SystemExit:
        pytest.fail("Models differ from the migrations:\n" + out.getvalue())


@pytest.mark.parametrize("seed", ["1", "2", "3"])
def test_migration_check_does_not_depend_on_hash_randomization(seed):
    # A set leaking into a constraint or default makes migrations flip between
    # runs. Running the check in fresh processes with different seeds catches it.
    result = subprocess.run(
        [sys.executable, "manage.py", "makemigrations", "--check", "--dry-run"],
        cwd=settings.BASE_DIR,
        env={**os.environ, "PYTHONHASHSEED": seed},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_choice_field_is_wide_enough_for_its_longest_choice():
    # Django never checks length on save(); the database does, at the worst moment.
    for model in apps.get_models():
        for field in model._meta.get_fields():
            if isinstance(field, models.CharField) and field.choices:
                longest = max(len(str(value))
                              for value, _label in field.flatchoices)
                assert field.max_length >= longest, (
                    f"{model.__name__}.{field.name} holds up to {longest} characters "
                    f"but max_length is {field.max_length}"
                )
