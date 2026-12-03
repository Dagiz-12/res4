import pytest

from apps.accounts.models import User
from apps.accounts.services import assign_role, seed_default_roles
from apps.tenancy.models import Branch, Organization

LOGIN = "/api/v1/auth/login/"
REFRESH = "/api/v1/auth/refresh/"
LOGOUT = "/api/v1/auth/logout/"
ME = "/api/v1/auth/me/"
PASSWORD = "x-Strong-pass-1"


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Demo Group", slug="demo")


@pytest.fixture
def user(org):
    return User.objects.create_user(username="abel", password=PASSWORD, organization=org)


def login(client, username="abel", password=PASSWORD):
    return client.post(LOGIN, {"username": username, "password": password}, format="json")


@pytest.mark.django_db
def test_login_returns_access_token_and_sets_a_locked_down_cookie(api_client, user):
    response = login(api_client)
    assert response.status_code == 200
    assert "access" in response.json()
    assert "refresh" not in str(response.json())  # never in the body
    cookie = response.cookies["refresh_token"]
    assert cookie["httponly"]
    assert cookie["samesite"] == "Strict"
    assert cookie["path"] == "/api/v1/auth/"


@pytest.mark.django_db
def test_wrong_password_and_unknown_user_look_identical(api_client, user):
    wrong = login(api_client, password="nope")
    unknown = login(api_client, username="ghost")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


@pytest.mark.django_db
def test_inactive_user_cannot_log_in(api_client, user):
    user.is_active = False
    user.save()
    assert login(api_client).status_code == 401


@pytest.mark.django_db
def test_login_is_throttled_per_username(api_client, user):
    for _ in range(5):
        assert login(api_client, password="nope").status_code == 401
    assert login(api_client, password="nope").status_code == 429


@pytest.mark.django_db
def test_me_requires_authentication(api_client):
    assert api_client.get(ME).status_code == 401


@pytest.mark.django_db
def test_garbage_bearer_token_is_rejected(api_client):
    api_client.credentials(HTTP_AUTHORIZATION="Bearer not.a.token")
    assert api_client.get(ME).status_code == 401


@pytest.mark.django_db
def test_me_returns_the_user_and_active_assignments(api_client, user, org):
    roles = seed_default_roles(org)
    branch = Branch.objects.create(organization=org, name="Main", code="MAIN")
    assign_role(user=user, role=roles["Waiter"], branch=branch)
    access = login(api_client).json()["access"]
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    body = api_client.get(ME).json()
    assert body["user"]["username"] == "abel"
    assert "password" not in str(body)
    assert body["assignments"] == [
        {"role": "Waiter", "branch": str(
            branch.public_id), "branch_name": "Main"}
    ]


@pytest.mark.django_db
def test_deactivated_user_loses_access_immediately(api_client, user):
    access = login(api_client).json()["access"]
    user.is_active = False
    user.save()
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    assert api_client.get(ME).status_code == 401  # token is still unexpired


@pytest.mark.django_db
def test_refresh_rotates_the_cookie_and_returns_a_new_access_token(api_client, user):
    old = login(api_client).cookies["refresh_token"].value
    response = api_client.post(REFRESH)
    assert response.status_code == 200
    assert "access" in response.json()
    assert response.cookies["refresh_token"].value != old


@pytest.mark.django_db
def test_refresh_without_a_cookie_is_rejected(api_client):
    assert api_client.post(REFRESH).status_code == 401


@pytest.mark.django_db
def test_replaying_an_old_refresh_token_logs_everything_out(api_client, user):
    first = login(api_client).cookies["refresh_token"].value
    second = api_client.post(REFRESH).cookies["refresh_token"].value

    api_client.cookies["refresh_token"] = first  # attacker replays the old one
    assert api_client.post(REFRESH).status_code == 401

    # the real user's newest token
    api_client.cookies["refresh_token"] = second
    # revocation survived the request
    assert api_client.post(REFRESH).status_code == 401


@pytest.mark.django_db
def test_logout_revokes_the_session_and_clears_the_cookie(api_client, user):
    cookie = login(api_client).cookies["refresh_token"].value
    response = api_client.post(LOGOUT)
    assert response.status_code == 204
    assert response.cookies["refresh_token"]["max-age"] == 0

    # even a copied token is now dead
    api_client.cookies["refresh_token"] = cookie
    assert api_client.post(REFRESH).status_code == 401
