import pytest

from apps.accounts.models import Role, RolePermission, User
from apps.accounts.services import assign_role

URL = "/api/v1/reports/price-suggestions/"


def query(branch, today, **overrides):
    params = {"branch": str(branch.public_id),
              "from": today.isoformat(), "to": today.isoformat()}
    params.update(overrides)
    return "?" + "&".join(f"{key}={value}" for key, value in params.items())


@pytest.mark.django_db
def test_only_people_who_may_see_costs_get_price_advice(api_client, org, make_user, main, today):
    assert api_client.get(URL + query(main, today)).status_code == 401
    api_client.force_authenticate(user=make_user("waiter", "Waiter", main))
    assert api_client.get(URL + query(main, today)).status_code == 403

    role = Role.objects.create(
        organization=org, name="Analyst")  # sees sales, not costs
    RolePermission.objects.create(role=role, codename="analytics.view")
    analyst = User.objects.create_user(
        username="analyst", password="x-Strong-pass-1", organization=org)
    assign_role(user=analyst, role=role, branch=main)
    api_client.force_authenticate(user=analyst)
    assert api_client.get(URL + query(main, today)).status_code == 403


@pytest.mark.django_db
def test_the_manager_gets_advice_with_the_arithmetic(api_client, make_user, main, today, scenario):
    scenario()
    api_client.force_authenticate(user=make_user("bm", "Branch Manager", main))
    body = api_client.get(URL + query(main, today)).json()
    pasta = body["suggestions"][0]
    assert (pasta["name"], pasta["action"], pasta["suggested_price"], pasta["target_price"]) == (
        "Pasta", "raise_price", "46.00", "58.00",
    )
    assert pasta["unit_cost"] == "20.000000" and pasta["food_cost_pct"] == "0.5000"
    assert body["settings"]["target_food_cost_pct"] == "0.35" and body["skipped"] == {
        "no_recipe": 0, "unavailable": 0}
    assert len(body["assumptions"]) == 2
    everything = api_client.get(
        URL + query(main, today, include_ok="true")).json()["suggestions"]
    assert len(everything) == 4


@pytest.mark.django_db
def test_branch_scope_and_parameters_are_enforced(api_client, make_user, main, bole, today):
    api_client.force_authenticate(user=make_user("bm", "Branch Manager", main))
    assert api_client.get(URL + query(bole, today)).status_code == 404
    assert api_client.get(URL).status_code == 400
    assert api_client.get(
        URL + query(main, today, **{"from": "soon"})).status_code == 400
