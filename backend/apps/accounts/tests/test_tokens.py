from datetime import timedelta

import jwt
import pytest
from django.conf import settings
from django.utils import timezone

from apps.accounts.models import RefreshToken, User
from apps.accounts.tokens import (
    TokenError, create_access_token, decode_access_token, revoke_all_sessions,
    revoke_refresh_token, rotate_refresh_token, start_session,
)
from apps.tenancy.models import Organization


@pytest.fixture
def user(db):
    org = Organization.objects.create(name="Demo Group", slug="demo")
    return User.objects.create_user(username="abel", password="x-Strong-pass-1", organization=org)


# ---------- access tokens ----------

@pytest.mark.django_db
def test_access_token_round_trip(user):
    payload = decode_access_token(create_access_token(user))
    assert payload["sub"] == str(user.public_id)


@pytest.mark.django_db
def test_expired_access_token_is_rejected(user):
    past = timezone.now() - timedelta(minutes=1)
    token = jwt.encode(
        {"sub": str(user.public_id), "iat": past,
         "exp": past, "typ": "access"},
        settings.SECRET_KEY, algorithm="HS256",
    )
    with pytest.raises(TokenError):
        decode_access_token(token)


def test_token_signed_with_another_key_is_rejected():
    now = timezone.now()
    forged = jwt.encode(
        {"sub": "x", "iat": now, "exp": now +
            timedelta(minutes=5), "typ": "access"},
        "attacker-key-that-is-long-enough-for-hs256", algorithm="HS256",
    )
    with pytest.raises(TokenError):
        decode_access_token(forged)


def test_unsigned_alg_none_token_is_rejected():
    now = timezone.now()
    unsigned = jwt.encode(
        {"sub": "x", "iat": now, "exp": now +
            timedelta(minutes=5), "typ": "access"},
        None, algorithm="none",
    )
    with pytest.raises(TokenError):
        decode_access_token(unsigned)


def test_token_without_expiry_is_rejected():
    token = jwt.encode({"sub": "x", "typ": "access"},
                       settings.SECRET_KEY, algorithm="HS256")
    with pytest.raises(TokenError):
        decode_access_token(token)


# ---------- refresh tokens ----------

@pytest.mark.django_db
def test_database_stores_only_a_hash_of_the_refresh_token(user):
    _, refresh = start_session(user)
    assert not RefreshToken.objects.filter(token_hash=refresh).exists()
    assert RefreshToken.objects.filter(user=user).count() == 1


@pytest.mark.django_db
def test_rotation_issues_a_new_pair_and_retires_the_old_token(user):
    _, refresh1 = start_session(user)
    access2, refresh2 = rotate_refresh_token(refresh1)
    assert refresh2 != refresh1
    assert decode_access_token(access2)["sub"] == str(user.public_id)
    assert RefreshToken.objects.filter(used_at__isnull=False).count() == 1


@pytest.mark.django_db
def test_reusing_a_rotated_token_kills_the_whole_session(user):
    _, refresh1 = start_session(user)
    _, refresh2 = rotate_refresh_token(refresh1)
    with pytest.raises(TokenError):
        rotate_refresh_token(refresh1)  # attacker replays the old token
    with pytest.raises(TokenError):
        # the legitimate newest token is dead too
        rotate_refresh_token(refresh2)


@pytest.mark.django_db
def test_expired_refresh_token_is_rejected(user):
    _, refresh = start_session(user)
    RefreshToken.objects.update(
        expires_at=timezone.now() - timedelta(seconds=1))
    with pytest.raises(TokenError):
        rotate_refresh_token(refresh)


@pytest.mark.django_db
def test_deactivated_user_cannot_refresh(user):
    _, refresh = start_session(user)
    user.is_active = False
    user.save()
    with pytest.raises(TokenError):
        rotate_refresh_token(refresh)


@pytest.mark.django_db
def test_logout_revokes_the_session(user):
    _, refresh = start_session(user)
    revoke_refresh_token(refresh)
    with pytest.raises(TokenError):
        rotate_refresh_token(refresh)


@pytest.mark.django_db
def test_logout_with_unknown_token_does_not_error():
    revoke_refresh_token("not-a-real-token")


@pytest.mark.django_db
def test_revoke_all_sessions_ends_every_login(user):
    _, refresh_a = start_session(user)
    _, refresh_b = start_session(user)  # e.g. a second tablet
    revoke_all_sessions(user)
    for token in (refresh_a, refresh_b):
        with pytest.raises(TokenError):
            rotate_refresh_token(token)
