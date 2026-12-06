import hashlib
import secrets
import uuid

import jwt
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import RefreshToken

from apps.audit import services as audit

ALGORITHM = "HS256"


class TokenError(Exception):
    """Raised for any invalid, expired, revoked or reused token."""


# ---------- access tokens (JWT) ----------

def create_access_token(user):
    now = timezone.now()
    payload = {
        "sub": str(user.public_id),  # public UUID, never the internal id
        "iat": now,
        "exp": now + settings.AUTH_ACCESS_TOKEN_LIFETIME,
        "typ": "access",
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)


def decode_access_token(token):
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            # always pin this, never trust the token's own header
            algorithms=[ALGORITHM],
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenError("Invalid or expired access token.") from exc
    if payload.get("typ") != "access":
        raise TokenError("Wrong token type.")
    return payload


# ---------- refresh tokens (opaque, stored hashed) ----------

def _hash(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def _issue_refresh_token(user, family, user_agent="", ip_address=None):
    raw = secrets.token_urlsafe(48)
    RefreshToken.objects.create(
        user=user,
        family=family,
        token_hash=_hash(raw),
        expires_at=timezone.now() + settings.AUTH_REFRESH_TOKEN_LIFETIME,
        user_agent=user_agent[:255],
        ip_address=ip_address,
    )
    return raw


@transaction.atomic
def start_session(user, *, user_agent="", ip_address=None):
    """Called after a successful login. Returns (access_token, refresh_token)."""
    raw = _issue_refresh_token(user, uuid.uuid4(), user_agent, ip_address)
    return create_access_token(user), raw


def rotate_refresh_token(raw, *, user_agent="", ip_address=None):
    """Exchange a refresh token for a new pair. Returns (access, refresh)."""
    result = _rotate(raw, user_agent, ip_address)
    if result is None:
        raise TokenError("Invalid refresh token.")
    return result


@transaction.atomic
def _rotate(raw, user_agent, ip_address):
    now = timezone.now()
    try:
        token = (
            RefreshToken.objects.select_for_update()
            .select_related("user")
            .get(token_hash=_hash(raw))
        )
    except RefreshToken.DoesNotExist:
        return None

    if token.revoked_at is not None or token.expires_at <= now:
        return None

    if token.used_at is not None:
        RefreshToken.objects.filter(
            family=token.family, revoked_at__isnull=True
        ).update(revoked_at=now, updated_at=now)
        audit.record(
            action="auth.refresh_reuse_detected", actor=token.user,
            summary="A rotated refresh token was presented again; the whole session was revoked.",
            after={"family": str(token.family)},
        )
        return None

    if not token.user.is_active:
        return None

    token.used_at = now
    token.save(update_fields=["used_at", "updated_at"])
    new_raw = _issue_refresh_token(
        token.user, token.family, user_agent, ip_address)
    return create_access_token(token.user), new_raw


@transaction.atomic
def revoke_refresh_token(raw):
    """Logout. Idempotent: an unknown token is silently ignored."""
    now = timezone.now()
    token = RefreshToken.objects.filter(token_hash=_hash(raw)).first()
    if token:
        RefreshToken.objects.filter(
            family=token.family, revoked_at__isnull=True
        ).update(revoked_at=now, updated_at=now)


@transaction.atomic
def revoke_all_sessions(user):
    """Used when a password changes or a staff member is deactivated."""
    now = timezone.now()
    RefreshToken.objects.filter(user=user, revoked_at__isnull=True).update(
        revoked_at=now, updated_at=now
    )
