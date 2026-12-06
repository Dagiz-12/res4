import uuid
from decimal import Decimal

import pytest
from django.db import IntegrityError, connection, transaction

from apps.audit import services as audit
from apps.audit.context import reset_context, set_context
from apps.audit.models import AuditEntry
from apps.core.models import AppendOnlyError


@pytest.mark.django_db
def test_an_entry_records_who_what_where_and_how(org, main, make_user):
    owner = make_user("owner", "Owner")
    request_id = uuid.uuid4()
    token = set_context(request_id=request_id,
                        ip="10.0.0.5", user_agent="Tablet/1.0")
    try:
        entry = audit.record(
            action="menu_item.updated", actor=owner, branch=main, obj=main, summary="Price changed",
            before={"base_price": Decimal("100.00")}, after={"base_price": Decimal("120.00")},
        )
    finally:
        reset_context(token)
    entry = AuditEntry.objects.get(pk=entry.pk)
    assert (entry.organization, entry.actor,
            entry.branch) == (org, owner, main)
    assert (entry.object_type, entry.object_id) == (
        "tenancy.branch", str(main.public_id))
    assert (entry.ip, entry.user_agent, entry.request_id) == (
        "10.0.0.5", "Tablet/1.0", request_id)
    assert entry.before == {"base_price": "100.00"} and entry.after == {
        "base_price": "120.00"}


@pytest.mark.django_db
def test_secrets_never_reach_the_log(org):
    entry = audit.record(
        action="user.updated", organization=org,
        after={"username": "abel", "pin": "1234", "nested": {"api_token": "abc", "ok": 1},
               "password_hash": "x"},
    )
    assert entry.after == {
        "username": "abel", "pin": "[redacted]",
        "nested": {"api_token": "[redacted]", "ok": 1}, "password_hash": "[redacted]",
    }


def test_diff_keeps_only_what_changed():
    before = {"name": "A", "code": "X", "price": Decimal("1.00")}
    after = {"name": "B", "code": "X", "price": Decimal("1.00")}
    assert audit.diff(before, after) == ({"name": "A"}, {"name": "B"})
    assert audit.diff(before, dict(before)) is None


@pytest.mark.django_db
def test_an_entry_rolls_back_with_the_action_it_describes(org):
    with pytest.raises(RuntimeError), transaction.atomic():
        audit.record(action="x.y", organization=org)
        raise RuntimeError("the action failed after it was logged")
    assert AuditEntry.objects.count() == 0


@pytest.mark.django_db
def test_entries_cannot_be_changed_through_the_orm(org):
    entry = audit.record(action="x.y", organization=org, summary="original")
    entry.summary = "tampered"
    with pytest.raises(AppendOnlyError):
        entry.save()
    with pytest.raises(AppendOnlyError):
        AuditEntry.objects.all().update(summary="tampered")
    with pytest.raises(AppendOnlyError):
        AuditEntry.objects.all().delete()


@pytest.mark.django_db
def test_the_database_itself_refuses_changes(org):
    audit.record(action="x.y", organization=org, summary="original")
    for statement in ("UPDATE audit_auditentry SET summary = 'tampered'", "DELETE FROM audit_auditentry"):
        with pytest.raises(IntegrityError), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(statement)
    assert AuditEntry.objects.get().summary == "original"
