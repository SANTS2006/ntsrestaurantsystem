"""Role switching: one person, several roles, and only the role switched to grants anything."""
import pytest

from apps.accounts.models import Membership, Role
from apps.core.models import AuditLog

from .conftest import client_for

STAFF = "/api/v1/staff/members/"
SWITCH = "/api/v1/auth/switch-role/"


def mem(world, key):
    return Membership.objects.get(user=world[key], restaurant=world["a"])


def edit(world, actor, target, **body):
    return client_for(world[actor], "alpha").patch(f"{STAFF}{mem(world, target).pk}/", body, format="json")


def switch(world, who, role, slug="alpha"):
    return client_for(world[who], slug).post(SWITCH, {"role": role}, format="json")


def me(world, who):
    return client_for(world[who], "alpha").get("/api/v1/auth/me/").json()["data"]


def can(world, who, url):
    return client_for(world[who], "alpha").get(url).status_code


def test_only_the_active_role_grants_access(world):
    assert edit(world, "admin_a", "mgr_a1", extra_roles=["cashier", "kitchen"]).status_code == 200
    data = me(world, "mgr_a1")
    assert data["role"] == "manager" and [r["role"] for r in data["roles"]] == ["manager", "cashier", "kitchen"]
    assert can(world, "mgr_a1", STAFF) == 200 and can(world, "mgr_a1", "/api/v1/customers/directory/") == 200

    assert switch(world, "mgr_a1", "kitchen").status_code == 200
    assert me(world, "mgr_a1")["role"] == "kitchen"
    for url in (STAFF, "/api/v1/customers/directory/", "/api/v1/payroll/employees/", "/api/v1/cashier/shifts/", "/api/v1/website/messages/"):
        assert can(world, "mgr_a1", url) == 403, url

    assert switch(world, "mgr_a1", "manager").status_code == 200 and can(world, "mgr_a1", STAFF) == 200
    assert AuditLog.objects.filter(action="auth.role_switched").count() == 2


def test_cannot_switch_to_a_role_that_is_not_held(world):
    for who, role in (("cashier_a1", "manager"), ("mgr_a1", "restaurant_admin"), ("cust_a", "cashier"), ("mgr_a1", "nonsense")):
        assert switch(world, who, role).status_code == 403
    assert switch(world, "mgr_a1", "manager", slug="bravo").status_code == 403
    assert me(world, "cust_a")["roles"] == []


def test_who_may_give_which_extra_roles(world):
    assert edit(world, "mgr_a1", "cashier_a1", extra_roles=["waiter"]).status_code == 200
    assert edit(world, "mgr_a1", "cashier_a1", extra_roles=["manager"]).status_code == 400
    assert edit(world, "admin_a", "cashier_a1", extra_roles=["restaurant_admin"]).status_code == 400
    assert edit(world, "cashier_a1", "kitchen_a1", extra_roles=["waiter"]).status_code == 403
    assert mem(world, "cashier_a1").roles == ["cashier", "waiter"]
    assert edit(world, "admin_a", "cashier_a1", extra_roles=[]).status_code == 200 and mem(world, "cashier_a1").roles == ["cashier"]


def test_an_extra_senior_role_protects_its_holder_even_while_acting_lower(world):
    edit(world, "admin_a", "cashier_a1", extra_roles=["manager"])
    assert mem(world, "cashier_a1").acting_role == "cashier"
    other = client_for(world["mgr_a1"], "alpha")
    assert other.post(f"{STAFF}{mem(world, 'cashier_a1').pk}/deactivate/", {}, format="json").status_code == 400
    assert edit(world, "mgr_a1", "cashier_a1", extra_roles=[]).status_code == 400


def test_an_administrator_gives_themselves_a_working_role_and_comes_back(world):
    assert edit(world, "admin_a", "admin_a", role="manager").status_code == 400  # never the main role
    r = edit(world, "admin_a", "admin_a", extra_roles=["cashier"])
    assert r.status_code == 400 and "branch" in str(r.json())
    assert edit(world, "admin_a", "admin_a", extra_roles=["cashier"], branch_ids=[world["a1"].pk]).status_code == 200
    assert switch(world, "admin_a", "cashier").status_code == 200
    data = me(world, "admin_a")
    assert data["role"] == "cashier" and data["branch_ids"] == [world["a1"].pk]  # no longer every branch
    assert can(world, "admin_a", STAFF) == 403
    assert switch(world, "admin_a", "restaurant_admin").status_code == 200 and can(world, "admin_a", STAFF) == 200


def test_removing_the_active_role_returns_to_the_main_role(world):
    edit(world, "admin_a", "cashier_a1", extra_roles=["kitchen"])
    switch(world, "cashier_a1", "kitchen")
    edit(world, "admin_a", "cashier_a1", extra_roles=[])
    m = mem(world, "cashier_a1")
    assert m.active_role == "" and m.acting_role == "cashier"


def test_extra_roles_count_for_two_step_verification_and_notifications(world, settings):
    from apps.accounts import mfa
    from apps.notifications.inapp import staff_at

    edit(world, "admin_a", "cashier_a1", extra_roles=["manager"])
    settings.MFA_ENFORCEMENT, settings.MFA_REQUIRED_ROLES = True, ("manager",)
    assert mfa.required_for(world["cashier_a1"])
    assert world["cashier_a1"] in staff_at(world["a"], world["a1"].pk, ("manager",))


@pytest.mark.parametrize("extra, status", [(["waiter"], 201), (["restaurant_admin"], 403), (["manager"], 403)])
def test_invitation_with_extra_roles(world, extra, status):
    r = client_for(world["mgr_a1"], "alpha").post("/api/v1/staff/invitations/", {
        "full_name": "New Person", "email": "new@a.com", "role": "cashier", "branch_ids": [world["a1"].pk], "extra_roles": extra}, format="json")
    assert r.status_code == status
    if status == 201:
        assert Membership.objects.get(user__email="new@a.com").roles == [Role.CASHIER, Role.WAITER]
