import uuid

from django.db import models


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class PublicIDModel(models.Model):
    public_id = models.UUIDField(
        default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        abstract = True


class BaseModel(PublicIDModel, TimeStampedModel):
    class Meta:
        abstract = True


class AppendOnlyError(Exception):
    pass


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError("Append-only rows cannot be updated.")

    def delete(self):
        raise AppendOnlyError("Append-only rows cannot be deleted.")

    def bulk_update(self, *args, **kwargs):
        raise AppendOnlyError("Append-only rows cannot be updated.")


class AppendOnlyModel(models.Model):
    """Rows can be inserted, never changed or removed (ledgers, audit trails)."""

    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("Append-only rows cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("Append-only rows cannot be deleted.")
