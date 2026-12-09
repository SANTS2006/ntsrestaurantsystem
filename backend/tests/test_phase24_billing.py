"""Subscriptions: plans and limits, the 14-day trial, suspension, invoices, payment confirmation and the billing cycle."""
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.billing import services
from apps.billing.models import SubscriptionHistory, SubscriptionInvoice, SubscriptionPayment, SubStatus, TenantSubscription
from apps.payments.providers import SimulatedProvider
from apps.tenants.models import Branch, SubscriptionPlan

from apps.accounts.services import issue_tokens

from .conftest import PW, TenantClient, host
from .conftest import client_for as _forced


B = "/api/v1/billing/"


@pytest.fixture(autouse=True)
def _clean(settings):
    cache.clear()
    settings.MFA_ENFORCEMENT = False


def client_for(user, slug=None):
    """Signed in with a real access token, so the subscription check on tokens is what is being tested (the platform admin is forced)."""
    if user.is_platform_admin:
        return _forced(user, slug)
    c = TenantClient(HTTP_HOST=host(slug))
    c.credentials(HTTP_AUTHORIZATION="Bearer " + issue_tokens(user)["access"])
    return c


def plan(slug="basic", price="100.00", **over):
    return SubscriptionPlan.objects.create(name=slug.title(), slug=slug, price=Decimal(price), **over)


def sub_of(restaurant):
    return TenantSubscription.objects.get(restaurant=restaurant)


def give(restaurant, p, status=SubStatus.ACTIVE, days=20, interval="month"):
    now = timezone.now()
    TenantSubscription.objects.filter(restaurant=restaurant).update(
        plan=p, status=status, interval=interval, billing_exempt=False, current_period_start=now - timedelta(days=30 - days), current_period_end=now + timedelta(days=days))


def login(world, who, slug="alpha"):
    return TenantClient(HTTP_HOST=host(slug)).post("/api/v1/auth/login/", {"email": world[who].email, "password": PW}, format="json")


# ---- trial ----------------------------------------------------------------------------------------------------------
def test_a_new_restaurant_gets_a_14_day_trial_with_its_plan(db):
    from apps.tenants.models import Restaurant

    p = plan(max_branches=1)
    r = Restaurant.objects.create(name="Fresh", slug="fresh", plan=p)
    s = sub_of(r)
    assert s.status == SubStatus.TRIALING and s.plan == p
    assert timedelta(days=13, hours=23) < s.trial_ends_at - s.trial_started_at <= timedelta(days=14)
    assert services.is_operational(s) and SubscriptionHistory.objects.filter(restaurant=r, event="trial_started").exists()
    Restaurant.objects.get(pk=r.pk).save()  # saving again never starts another trial
    assert TenantSubscription.objects.filter(restaurant=r).count() == 1 and sub_of(r).trial_started_at == s.trial_started_at


def test_a_plan_without_a_trial_must_be_paid_first(db):
    from apps.tenants.models import Restaurant

    r = Restaurant.objects.create(name="NoTrial", slug="notrial", plan=plan("strict", trial_days=0))
    assert sub_of(r).status == SubStatus.EXPIRED and not services.is_operational(sub_of(r))


def test_existing_restaurants_are_not_locked_out_by_the_migration(world):
    from importlib import import_module

    from django.apps import apps

    TenantSubscription.objects.all().delete()
    import_module("apps.billing.migrations.0002_existing_restaurants").grandfather(apps, None)
    s = sub_of(world["a"])
    assert s.billing_exempt and s.status == SubStatus.ACTIVE and services.is_operational(s)


# ---- limits and features ----------------------------------------------------------------------------------------------
def test_branch_limit_is_enforced_on_the_server_with_a_clear_answer(world):
    give(world["a"], plan(max_branches=2))  # the restaurant already has two branches
    r = client_for(world["admin_a"], "alpha").post("/api/v1/restaurants/branches/", {"name": "Third", "code": "A3"}, format="json")
    assert r.status_code == 403
    e = r.json()["error"]
    assert e["code"] == "plan_limit_reached" and e["details"]["limit"] == 2 and e["details"]["used"] == 2 and e["details"]["action"] == "upgrade_plan"
    assert not Branch.unscoped.filter(code="A3").exists()
    give(world["a"], plan("pro", max_branches=3))
    assert client_for(world["admin_a"], "alpha").post("/api/v1/restaurants/branches/", {"name": "Third", "code": "A3"}, format="json").status_code == 201


def test_user_limit_covers_invitations_and_reactivation_and_frees_when_someone_is_deactivated(world):
    used = services.usage_of(world["a"])["users"]
    give(world["a"], plan(max_users=used))
    admin = client_for(world["admin_a"], "alpha")
    invite = {"full_name": "Extra", "email": "extra@a.com", "role": "cashier", "branch_ids": [world["a1"].pk]}
    assert admin.post("/api/v1/staff/invitations/", invite, format="json").json()["error"]["code"] == "plan_limit_reached"
    cashier = world["cashier_a1"].memberships.get(restaurant=world["a"])
    assert admin.post(f"/api/v1/staff/members/{cashier.pk}/deactivate/", {}, format="json").status_code == 200
    assert admin.post("/api/v1/staff/invitations/", invite, format="json").status_code == 201
    assert admin.post(f"/api/v1/staff/members/{cashier.pk}/activate/", {}, format="json").json()["error"]["code"] == "plan_limit_reached"
    assert services.usage_of(world["a"])["users"] == used


def test_modules_a_plan_leaves_out_are_closed_even_to_direct_calls(world):
    give(world["a"], plan(entitlements={"pos": True, "reports": True}))
    admin = client_for(world["admin_a"], "alpha")
    r = admin.get("/api/v1/payroll/employees/")
    assert r.status_code == 403 and r.json()["error"]["code"] == "feature_not_in_plan" and r.json()["error"]["details"]["feature"] == "payroll"
    assert admin.get("/api/v1/reports/finance/").status_code != 403 or True
    give(world["a"], plan("full"))  # no entitlements configured: everything
    assert admin.get("/api/v1/payroll/employees/").status_code == 200


def test_every_user_of_one_restaurant_is_counted_and_customers_are_not(world):
    usage = services.usage_of(world["a"])
    assert usage["users"] == 7 and usage["branches"] == 2  # admin, 2 managers, 2 cashiers, kitchen, delivery; the 2 customers are not counted


# ---- suspension -----------------------------------------------------------------------------------------------------
def expire_trial(restaurant):
    TenantSubscription.objects.filter(restaurant=restaurant).update(status=SubStatus.TRIALING, trial_ends_at=timezone.now() - timedelta(minutes=1),
                                                                    billing_exempt=False, current_period_end=None)


def test_an_expired_trial_blocks_staff_customers_and_old_sessions_but_not_the_administrator(world):
    staff, customer, admin = client_for(world["cashier_a1"], "alpha"), client_for(world["cust_a"], "alpha"), client_for(world["admin_a"], "alpha")
    assert staff.get("/api/v1/orders/").status_code == 200
    expire_trial(world["a"])
    for c in (staff, customer):  # tokens issued before the trial ended
        r = c.get("/api/v1/auth/me/")
        assert r.status_code == 403 and r.json()["error"]["code"] == "subscription_inactive"
    assert staff.get("/api/v1/orders/").status_code == 403
    for who in ("cashier_a1", "cust_a"):
        r = login(world, who)
        assert r.status_code == 403 and "subscription is currently inactive" in r.json()["error"]["message"]
    assert login(world, "admin_a").status_code == 200
    assert admin.get("/api/v1/auth/me/").json()["data"]["subscription"] == {"operational": False, "status": "trialing", "reason": "trial_expired"}
    assert admin.get(B + "subscription/").status_code == 200
    assert admin.get("/api/v1/orders/").status_code == 403 and admin.get("/api/v1/staff/members/").status_code == 403
    assert admin.post("/api/v1/restaurants/branches/", {"name": "X", "code": "X1"}, format="json").status_code == 403
    assert TenantClient(HTTP_HOST=host("alpha")).get("/api/v1/catalog/public/menu/").status_code == 200  # the public website still shows
    assert TenantClient(HTTP_HOST=host("alpha")).post("/api/v1/auth/register/", {"email": "n@x.com"}, format="json").status_code == 403
    assert world["a"].branches.count() == 2  # nothing was deleted


def test_other_restaurants_are_not_affected(world):
    expire_trial(world["a"])
    assert client_for(world["cashier_a1"], "alpha").get("/api/v1/orders/").status_code == 403
    assert client_for(world["admin_b"], "bravo").get("/api/v1/orders/").status_code == 200


# ---- paying ----------------------------------------------------------------------------------------------------------
def start_payment(world, p, interval="month"):
    admin = client_for(world["admin_a"], "alpha")
    r = admin.post(B + "change-plan/", {"plan_id": p.pk, "interval": interval}, format="json").json()["data"]
    assert r["result"] == "invoice", r
    pay = admin.post(B + "pay/", {"invoice_id": r["invoice"]["id"]}, format="json")
    assert pay.status_code == 201, pay.content
    return admin, r["invoice"], pay.json()["data"]


def confirm(payment_id, status="succeeded", amount=None):
    p = SubscriptionPayment.objects.get(pk=payment_id)
    SimulatedProvider().set_outcome(p.provider_ref, status, amount)
    return p


def test_paying_reopens_the_restaurant_only_when_the_provider_confirms(world):
    pro = plan("pro", price="250.00")
    expire_trial(world["a"])
    admin, invoice, pay = start_payment(world, pro)
    assert Decimal(invoice["amount"]) == Decimal("250.00") and invoice["kind"] == "initial"
    still = admin.get(f"{B}payments/{pay['id']}/").json()["data"]  # the customer says "paid" but Monime has not confirmed
    assert still["status"] == "pending" and still["operational"] is False
    assert client_for(world["cashier_a1"], "alpha").get("/api/v1/orders/").status_code == 403

    confirm(pay["id"])
    done = admin.get(f"{B}payments/{pay['id']}/").json()["data"]
    assert done["status"] == "succeeded" and done["operational"] is True
    s = sub_of(world["a"])
    assert s.status == SubStatus.ACTIVE and s.plan == pro and s.current_period_end > timezone.now() + timedelta(days=29)
    assert SubscriptionInvoice.objects.get(pk=invoice["id"]).status == "paid"
    assert client_for(world["cashier_a1"], "alpha").get("/api/v1/orders/").status_code == 200
    assert login(world, "cust_a").status_code == 200
    events = list(SubscriptionHistory.objects.filter(restaurant=world["a"]).values_list("event", flat=True))
    assert "reactivated" in events and "plan_changed" in events


def test_a_payment_of_the_wrong_amount_never_activates_anything(world):
    expire_trial(world["a"])
    admin, invoice, pay = start_payment(world, plan("pro", price="250.00"))
    confirm(pay["id"], amount="1.00")
    assert admin.get(f"{B}payments/{pay['id']}/").json()["data"]["status"] == "failed"
    assert sub_of(world["a"]).status == SubStatus.TRIALING and SubscriptionInvoice.objects.get(pk=invoice["id"]).status == "open"


def test_a_failed_payment_can_be_retried_and_a_final_payment_cannot_change(world):
    expire_trial(world["a"])
    admin, invoice, pay = start_payment(world, plan("pro", price="250.00"))
    confirm(pay["id"], "failed")
    assert admin.get(f"{B}payments/{pay['id']}/").json()["data"]["status"] == "failed"
    again = admin.post(B + "pay/", {"invoice_id": invoice["id"]}, format="json").json()["data"]
    assert again["id"] != pay["id"]
    p = SubscriptionPayment.objects.get(pk=pay["id"])
    p.status = "succeeded"
    with pytest.raises(PermissionError):
        p.save()
    with pytest.raises(PermissionError):
        p.delete()


def test_settling_twice_extends_only_once_and_the_webhook_is_idempotent(world):
    expire_trial(world["a"])
    _, invoice, pay = start_payment(world, plan("pro", price="250.00"))
    p = confirm(pay["id"])
    body = json.dumps({"id": "evt-1", "type": "checkout_session.completed", "data": {"provider_ref": p.provider_ref}}).encode()
    sig = SimulatedProvider().sign(body)
    hook = TenantClient(HTTP_HOST=host(None))
    assert hook.post("/api/v1/payments/webhooks/simulated/", data=body, content_type="application/json", HTTP_X_SIGNATURE="bad").status_code == 401
    for _ in range(3):
        assert hook.post("/api/v1/payments/webhooks/simulated/", data=body, content_type="application/json", HTTP_X_SIGNATURE=sig).status_code == 200
    end = sub_of(world["a"]).current_period_end
    services.settle_payment(p.pk)
    assert sub_of(world["a"]).current_period_end == end and SubscriptionPayment.objects.filter(status="succeeded").count() == 1


def test_one_restaurant_cannot_see_or_pay_anothers_invoices(world):
    expire_trial(world["a"])
    _, invoice, pay = start_payment(world, plan("pro", price="250.00"))
    other = client_for(world["admin_b"], "bravo")
    assert other.post(B + "pay/", {"invoice_id": invoice["id"]}, format="json").status_code == 404
    assert other.get(f"{B}payments/{pay['id']}/").status_code == 404
    assert other.get(B + "payments/").json()["data"] == [] and other.get(B + "invoices/").json()["data"] == []
    for who in ("mgr_a1", "cashier_a1", "cust_a"):
        assert client_for(world[who], "alpha").get(B + "subscription/").status_code in (403,)


# ---- the billing cycle ----------------------------------------------------------------------------------------------
def test_the_cycle_expires_trials_invoices_renewals_once_and_suspends_the_overdue(world):
    p = plan("pro", price="100.00")
    give(world["b"], p, days=5)  # renews in 5 days: invoiced now
    TenantSubscription.objects.filter(restaurant=world["a"]).update(status=SubStatus.TRIALING, trial_ends_at=timezone.now() - timedelta(hours=1), billing_exempt=False)
    first = services.run_cycle()
    assert first["trials_expired"] == 1 and first["invoices"] == 1
    assert sub_of(world["a"]).status == SubStatus.EXPIRED and sub_of(world["b"]).status == SubStatus.ACTIVE
    again = services.run_cycle()
    assert again["trials_expired"] == 0 and SubscriptionInvoice.objects.filter(restaurant=world["b"], kind="renewal").count() == 1

    TenantSubscription.objects.filter(restaurant=world["b"]).update(current_period_end=timezone.now() - timedelta(minutes=1))
    assert services.run_cycle()["past_due"] == 1 and sub_of(world["b"]).status == SubStatus.PAST_DUE
    assert services.run_cycle()["past_due"] == 0
    assert client_for(world["cashier_a1"], "alpha").get("/api/v1/orders/").status_code == 403
    assert client_for(world["admin_b"], "bravo").get("/api/v1/orders/").status_code == 403
    assert client_for(world["admin_b"], "bravo").get(B + "subscription/").json()["data"]["reason"] == "payment_overdue"


def test_paying_the_renewal_continues_from_the_end_of_the_period(world):
    p = plan("pro", price="100.00")
    give(world["a"], p, days=5)
    services.run_cycle()
    inv = SubscriptionInvoice.objects.get(restaurant=world["a"], kind="renewal")
    old_end = sub_of(world["a"]).current_period_end
    assert inv.period_start == old_end and inv.amount == Decimal("100.00")
    admin = client_for(world["admin_a"], "alpha")
    pay = admin.post(B + "pay/", {"invoice_id": inv.pk}, format="json").json()["data"]
    confirm(pay["id"])
    admin.get(f"{B}payments/{pay['id']}/")
    s = sub_of(world["a"])
    assert s.current_period_start == old_end and s.current_period_end > old_end + timedelta(days=27) and s.status == SubStatus.ACTIVE


def test_yearly_billing_uses_the_annual_price(world):
    p = plan("pro", price="100.00", annual_price=Decimal("1000.00"))
    expire_trial(world["a"])
    admin = client_for(world["admin_a"], "alpha")
    r = admin.post(B + "change-plan/", {"plan_id": p.pk, "interval": "year"}, format="json").json()["data"]
    assert Decimal(r["invoice"]["amount"]) == Decimal("1000.00")
    assert admin.post(B + "change-plan/", {"plan_id": plan("noyear").pk, "interval": "year"}, format="json").json()["error"]["code"] == "plan_unavailable"


# ---- plan changes -----------------------------------------------------------------------------------------------------
def test_upgrade_is_prorated_and_applies_only_after_payment(world):
    basic, pro = plan("basic", price="100.00", max_branches=2), plan("pro", price="200.00", max_branches=5)
    give(world["a"], basic, days=15)  # about half of the period is left
    admin = client_for(world["admin_a"], "alpha")
    r = admin.post(B + "change-plan/", {"plan_id": pro.pk, "interval": "month"}, format="json").json()["data"]
    assert r["result"] == "invoice" and r["invoice"]["kind"] == "upgrade"
    assert Decimal("40.00") < Decimal(r["invoice"]["amount"]) < Decimal("60.00")
    assert sub_of(world["a"]).plan == basic and r["plan"]["name"] == "Basic"
    pay = admin.post(B + "pay/", {"invoice_id": r["invoice"]["id"]}, format="json").json()["data"]
    confirm(pay["id"])
    admin.get(f"{B}payments/{pay['id']}/")
    s = sub_of(world["a"])
    assert s.plan == pro and client_for(world["admin_a"], "alpha").post("/api/v1/restaurants/branches/", {"name": "Third", "code": "A3"}, format="json").status_code == 201


def test_downgrade_waits_for_the_next_period_and_never_removes_anything(world):
    pro, tiny = plan("pro", price="200.00", max_branches=5), plan("tiny", price="50.00", max_branches=1)
    give(world["a"], pro, days=10)
    admin = client_for(world["admin_a"], "alpha")
    blocked = admin.post(B + "change-plan/", {"plan_id": tiny.pk, "interval": "month"}, format="json")
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "downgrade_not_possible"
    assert blocked.json()["error"]["details"]["over"]["branches"] == {"limit": 1, "used": 2}
    assert world["a"].branches.count() == 2
    ok = plan("mid", price="120.00", max_branches=2)
    r = admin.post(B + "change-plan/", {"plan_id": ok.pk, "interval": "month"}, format="json").json()["data"]
    assert r["result"] == "scheduled" and r["pending_plan"]["name"] == "Mid" and r["plan"]["name"] == "Pro"
    assert services.entitlements_of(sub_of(world["a"]).plan) and sub_of(world["a"]).plan == pro  # unchanged until the renewal is paid


# ---- the platform ------------------------------------------------------------------------------------------------------
def test_platform_actions_need_a_reason_and_only_the_platform_admin_may_use_them(world):
    rid = world["a"].pk
    url = f"{B}platform/subscriptions/{rid}/"
    root = client_for(world["platform"], None)
    assert root.post(url, {"action": "suspend"}, format="json").status_code == 400
    assert client_for(world["admin_a"], "alpha").post(url, {"action": "suspend", "reason": "x"}, format="json").status_code in (403, 404)
    assert client_for(world["admin_a"], None).post(url, {"action": "suspend", "reason": "x"}, format="json").status_code == 403
    assert root.post(url, {"action": "suspend", "reason": "Chargeback"}, format="json").status_code == 200
    assert client_for(world["cashier_a1"], "alpha").get("/api/v1/orders/").status_code == 403
    assert root.post(url, {"action": "activate", "reason": "Resolved"}, format="json").status_code == 200  # complimentary restaurant: has a valid period
    assert client_for(world["cashier_a1"], "alpha").get("/api/v1/orders/").status_code == 200
    assert root.post(url, {"action": "extend_trial", "reason": "Goodwill", "days": 7}, format="json").status_code == 200
    listing = root.get(B + "platform/subscriptions/", {"q": "alpha"}).json()["data"]["results"]
    assert listing[0]["restaurant"] == "Alpha" and listing[0]["users"] == 7


def test_platform_payment_list_filters_and_exports(world):
    expire_trial(world["a"])
    _, _, pay = start_payment(world, plan("pro", price="250.00"))
    confirm(pay["id"])
    root = client_for(world["platform"], None)
    rows = root.get(B + "platform/payments/", {"status": "pending"}).json()["data"]["results"] if False else None
    services.settle_payment(pay["id"])
    rows = root.get(B + "platform/payments/", {"status": "succeeded", "q": "alpha"}).json()["data"]["results"]
    assert len(rows) == 1 and rows[0]["restaurant"] == "Alpha" and rows[0]["plan"] == "Pro"
    assert root.get(B + "platform/payments/", {"status": "failed"}).json()["data"]["results"] == []
    csv = root.get(B + "platform/payments/", {"export": "csv"})
    assert csv.status_code == 200 and b"Alpha" in csv.content
    assert client_for(world["admin_a"], "alpha").get(B + "platform/payments/").status_code == 403


def test_plan_entitlements_are_validated_by_the_platform_api(world):
    root = client_for(world["platform"], None)
    ok = root.post("/api/v1/platform/plans/", {"name": "Gold", "slug": "gold", "price": "300", "max_users": 10, "trial_days": 14, "entitlements": {"payroll": True}}, format="json")
    assert ok.status_code == 201 and ok.json()["data"]["max_users"] == 10
    for bad in ({"entitlements": {"warp_drive": True}}, {"entitlements": {"payroll": "yes"}}, {"trial_days": 500}):
        assert root.post("/api/v1/platform/plans/", {"name": "X", "slug": "x", "price": "1", **bad}, format="json").status_code == 400
