"""Platform administrator roles, analytics and permanent company deletion."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.accounts.models import User
from apps.tenants.models import Restaurant

from .conftest import PW, client_for
from .test_phase24_billing import B, confirm, give, plan, start_payment, sub_of


@pytest.fixture(autouse=True)
def _clean(settings):
    cache.clear()
    settings.MFA_ENFORCEMENT = False


def admin(role, email=None):
    return User.objects.create_user(email or f"{role}@x.com", PW, is_platform_admin=True, platform_role=role, email_verified=True)


def hit(user, method, url, **body):
    c = client_for(user, None)
    return getattr(c, method)(url, body, format="json") if method != "get" else c.get(url)


def test_each_role_reaches_only_what_it_may(world):
    support, finance, platform = admin("support_admin"), admin("finance_admin"), admin("platform_admin")
    R, P = "/api/v1/platform/restaurants/", "/api/v1/platform/plans/"
    a = world["a"].pk
    # support looks but does not touch
    assert hit(support, "get", R).status_code == 200 and hit(support, "get", P).status_code == 200
    assert hit(support, "post", f"{R}{a}/suspend/", reason="x").status_code == 403
    assert hit(support, "post", f"{B}platform/plans/1/price/", reason="x", price="1").status_code == 403
    assert hit(support, "get", f"{B}platform/analytics/").status_code == 403
    assert hit(support, "get", "/api/v1/payments/platform/withdrawals/").status_code == 403
    # finance sees money, may withdraw, but cannot manage companies or plans
    assert hit(finance, "get", f"{B}platform/analytics/").status_code == 200
    assert hit(finance, "get", "/api/v1/payments/platform/withdrawals/").status_code == 200
    assert hit(finance, "post", f"{R}{a}/suspend/", reason="x").status_code == 403
    assert hit(finance, "post", P, name="N", slug="n", price="1").status_code == 403
    # the platform administrator manages companies and plans but not withdrawals, admins or purging
    assert hit(platform, "post", f"{R}{a}/suspend/", reason="x").status_code == 200
    assert hit(platform, "post", "/api/v1/payments/platform/withdrawals/", amount="5", provider_id="slb001", account_number="123456789").status_code == 403
    assert hit(platform, "get", "/api/v1/platform/admins/").status_code == 403
    assert hit(platform, "post", f"{R}{a}/purge/").status_code == 403
    # the super administrator may do everything
    assert hit(world["platform"], "get", "/api/v1/platform/admins/").status_code == 200


def test_me_tells_the_screens_what_the_role_allows(world):
    me = client_for(admin("finance_admin"), None).get("/api/v1/auth/me/").data["data"]
    assert me["platform_role"] == "finance_admin" and "finance.withdraw" in me["platform_permissions"] and "companies.manage" not in me["platform_permissions"]


def test_super_administrators_manage_the_team_and_cannot_lock_themselves_out(world):
    root = world["platform"]
    r = hit(root, "post", "/api/v1/platform/admins/", email="Fin@x.com", full_name="Fin", platform_role="finance_admin")
    assert r.status_code == 201 and r.data["data"]["role"] == "finance_admin"
    fin = User.objects.get(email="fin@x.com")
    assert not fin.has_usable_password() and fin.is_platform_admin
    assert hit(root, "post", "/api/v1/platform/admins/", email="fin@x.com", platform_role="support_admin").status_code == 400
    assert hit(root, "patch", f"/api/v1/platform/admins/{root.pk}/", platform_role="support_admin").status_code == 400  # the only super administrator
    assert hit(root, "patch", f"/api/v1/platform/admins/{root.pk}/", is_active=False).status_code == 400
    before = fin.token_version
    assert hit(root, "patch", f"/api/v1/platform/admins/{fin.pk}/", platform_role="support_admin").status_code == 200
    fin.refresh_from_db()
    assert fin.platform_role == "support_admin" and fin.token_version == before + 1  # sessions are revoked so the new role applies at once
    second = admin("super_admin", "second@x.com")
    assert hit(second, "patch", f"/api/v1/platform/admins/{root.pk}/", platform_role="platform_admin").status_code == 200  # fine: another super administrator does it
    assert second.is_active


def test_analytics_are_computed_from_real_subscriptions_and_payments(world):
    p = plan("pro", "200.00")
    give(world["a"], p)
    sub = sub_of(world["a"])
    data = hit(world["platform"], "get", f"{B}platform/analytics/").data["data"]
    assert data["companies"]["total"] == 2 and data["subscriptions"]["active"] + data["subscriptions"]["trialing"] + data["subscriptions"]["complimentary"] >= 1
    assert set(data["revenue"]) >= {"last_30_days", "this_month", "all_time", "by_month"} and len(data["revenue"]["by_month"]) == 6
    assert Decimal(data["recurring"]["annual"]) == Decimal(data["recurring"]["monthly"]) * 12
    assert sub.restaurant_id == world["a"].pk


def test_a_company_can_only_be_removed_for_good_when_deleted_old_enough_confirmed_and_by_a_super_administrator(world, settings):
    settings.COMPANY_PURGE_MIN_DAYS = 30
    root, r = world["platform"], world["b"]
    url = f"/api/v1/platform/restaurants/{r.pk}/purge/"
    body = {"reason": "Closed at their request", "confirm": r.slug, "understand": True}
    assert hit(root, "post", url, **body).status_code == 400  # not deleted yet
    assert hit(root, "post", f"/api/v1/platform/restaurants/{r.pk}/delete/", reason="closing", confirm=r.slug).status_code == 200
    assert hit(root, "post", url, **body).status_code == 400  # kept for 30 days first
    Restaurant.unscoped_objects.filter(pk=r.pk).update(deleted_at=timezone.now() - timedelta(days=31))
    assert hit(root, "post", url, reason="x", confirm="wrong", understand=True).status_code == 400
    assert hit(root, "post", url, reason="x", confirm=r.slug).status_code == 400  # must tick that it cannot be undone
    ok = hit(root, "post", url, **body)
    assert ok.status_code == 200, ok.content
    assert not Restaurant.unscoped_objects.filter(pk=r.pk).exists()
    assert Restaurant.unscoped_objects.filter(pk=world["a"].pk).exists()
    from apps.core.models import AuditLog

    assert AuditLog.objects.filter(action="restaurant.purged", metadata__slug="bravo").exists()


def test_a_company_with_subscription_money_records_is_refused_and_stays_deleted(world, settings):
    settings.COMPANY_PURGE_MIN_DAYS = 0
    p = plan("pro", "200.00")
    give(world["a"], p)
    _, _, pay = start_payment(world, plan("max", "300.00"))
    confirm(pay["id"])
    root = world["platform"]
    assert hit(root, "post", f"/api/v1/platform/restaurants/{world['a'].pk}/delete/", reason="closing", confirm="alpha").status_code == 200
    r = hit(root, "post", f"/api/v1/platform/restaurants/{world['a'].pk}/purge/", reason="x", confirm="alpha", understand=True)
    assert r.status_code == 400 and "financial records" in r.content.decode()
    assert Restaurant.unscoped_objects.filter(pk=world["a"].pk, status="deleted").exists()


def test_data_management_edits_and_hides_records_of_any_restaurant_with_a_reason_and_a_trail(world):
    from apps.accounts.models import Membership
    from apps.core.models import AuditLog

    root = world["platform"]
    m = Membership.objects.get(user=world["cust_a"], restaurant=world["a"])
    D = "/api/v1/platform/data/people/"
    found = hit(root, "get", D + "?q=cust@a.com").data["data"]["results"]
    assert [r["restaurant"] for r in found] == ["Alpha"]
    assert hit(root, "patch", f"{D}{m.pk}/", full_name="Ada Cole").status_code == 400  # a reason is required
    ok = hit(root, "patch", f"{D}{m.pk}/", full_name="Ada Cole", phone="076 111 222", reason="Customer phoned support", email="evil@x.com")
    assert ok.status_code == 200 and ok.data["data"]["phone"] == "+23276111222"
    world["cust_a"].refresh_from_db()
    assert world["cust_a"].full_name == "Ada Cole" and world["cust_a"].email == "cust@a.com"  # only allow-listed fields change
    assert AuditLog.objects.filter(action="data.edited", restaurant=world["a"], metadata__reason="Customer phoned support").exists()
    assert hit(root, "post", f"{D}{m.pk}/", action="remove", reason="Duplicate account").status_code == 200
    m.refresh_from_db()
    assert not m.is_active
    assert hit(root, "post", f"{D}{m.pk}/", action="remove", reason="again").status_code == 400
    assert hit(root, "post", f"{D}{m.pk}/", action="restore", reason="Mistake").status_code == 200
    assert hit(root, "get", "/api/v1/platform/data/unknown/").status_code == 404
    support = admin("support_admin")
    plat = admin("platform_admin")
    assert hit(support, "get", D).status_code == 403 and hit(plat, "get", D).status_code == 200
    assert hit(plat, "patch", f"{D}{m.pk}/", full_name="X", reason="r").status_code == 403
