"""Plan management (prices with history, archive, delete, migrate, performance) and company suspend / delete / restore."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.billing import plans, services
from apps.billing.models import PlanPriceChange, SubscriptionInvoice, SubscriptionPayment, SubStatus, TenantSubscription
from apps.tenants.models import CompanyStatusHistory, Restaurant, SubscriptionPlan

from .conftest import TenantClient, client_for, host
from .test_phase24_billing import B, client_for as real_client, confirm, expire_trial, give, plan, start_payment, sub_of

P = "/api/v1/platform/plans/"


@pytest.fixture(autouse=True)
def _clean(settings):
    cache.clear()
    settings.MFA_ENFORCEMENT = False


def root(world):
    return client_for(world["platform"], None)


def price(world, p, **body):
    return root(world).post(f"{B}platform/plans/{p.pk}/price/", {"reason": "Costs went up", **body}, format="json")


# ---- plans: editing ---------------------------------------------------------------------------------------------------
def test_plan_edit_cannot_change_prices_or_used_codes_or_go_negative(world):
    p = plan("basic", price="100.00", max_branches=2)
    give(world["a"], p)
    r = root(world)
    assert r.patch(f"{P}{p.pk}/", {"max_users": 20, "description": "New text"}, format="json").status_code == 200
    assert r.patch(f"{P}{p.pk}/", {"price": "90.00"}, format="json").status_code == 400  # prices have their own, audited, tool
    assert r.patch(f"{P}{p.pk}/", {"slug": "renamed"}, format="json").status_code == 400  # a subscriber uses this code
    assert r.patch(f"{P}{p.pk}/", {"interval": "year"}, format="json").status_code == 400
    assert r.post(P, {"name": "Dup", "slug": "basic", "price": "1"}, format="json").status_code == 400
    assert r.post(P, {"name": "Neg", "slug": "neg", "price": "-5"}, format="json").status_code == 400
    unused = plan("unused")
    assert r.patch(f"{P}{unused.pk}/", {"slug": "fresh-code"}, format="json").status_code == 200
    assert client_for(world["admin_a"], "alpha").patch(f"{P}{p.pk}/", {"max_users": 1}, format="json").status_code in (403, 404)


# ---- plans: pricing ---------------------------------------------------------------------------------------------------
def test_price_change_keeps_history_and_protects_what_subscribers_agreed(world):
    p = plan("basic", price="100.00")
    give(world["a"], p, days=5)  # renews soon
    TenantSubscription.objects.filter(restaurant=world["a"]).update(agreed_price=None)
    assert price(world, p, price="120.00").json()["error"]["code"] == "confirmation_required"  # one restaurant is paying this plan
    ok = price(world, p, price="120.00", confirm=True)
    assert ok.status_code == 201 and ok.json()["data"]["state"] == "applied"
    p.refresh_from_db()
    assert p.price == Decimal("120.00")
    assert sub_of(world["a"]).agreed_price == Decimal("100.00")  # frozen for the existing subscriber
    services.run_cycle()
    inv = SubscriptionInvoice.objects.get(restaurant=world["a"], kind="renewal")
    assert inv.amount == Decimal("100.00")  # ... so their renewal is billed at the agreed price
    price(world, p, price="150.00", confirm=True)
    assert SubscriptionInvoice.objects.get(pk=inv.pk).amount == Decimal("100.00")  # an invoice already issued never changes
    expire_trial(world["b"])
    r = client_for(world["admin_b"], "bravo")
    quote = real_client(world["admin_b"], "bravo").post(B + "change-plan/", {"plan_id": p.pk, "interval": "month"}, format="json").json()["data"]
    assert Decimal(quote["invoice"]["amount"]) == Decimal("150.00")  # a new subscriber pays today's price
    history = root(world).get(f"{B}platform/plans/{p.pk}/pricing-history/").json()["data"]
    assert [(h["old_price"], h["new_price"]) for h in history] == [("120.00", "150.00"), ("100.00", "120.00")]
    assert history[0]["changed_by"] and history[0]["reason"] == "Costs went up" and r is not None


def test_moving_existing_subscribers_needs_notice_and_tells_them(world, settings, django_capture_on_commit_callbacks):
    from apps.notifications.models import Notification

    p = plan("basic", price="100.00")
    give(world["a"], p)
    soon = price(world, p, price="130.00", confirm=True, apply_to_existing=True, effective_at=(timezone.now() + timedelta(days=2)).isoformat())
    assert soon.status_code == 403 and soon.json()["error"]["code"] == "notice_required"
    when = timezone.now() + timedelta(days=20)
    with django_capture_on_commit_callbacks(execute=True):
        scheduled = price(world, p, price="130.00", confirm=True, apply_to_existing=True, effective_at=when.isoformat())
    assert scheduled.status_code == 201 and scheduled.json()["data"]["state"] == "scheduled"
    p.refresh_from_db()
    assert p.price == Decimal("100.00")  # nothing changes before the date
    note = Notification.objects.get(user=world["admin_a"], title="Your plan price is changing")
    assert "130" in note.body and "100" in note.body
    change = PlanPriceChange.objects.get(plan=p)
    PlanPriceChange.objects.filter(pk=change.pk).update(effective_at=timezone.now() - timedelta(minutes=1))
    assert services.run_cycle()["price_changes"] == 1 and services.run_cycle()["price_changes"] == 0
    p.refresh_from_db()
    assert p.price == Decimal("130.00") and sub_of(world["a"]).agreed_price is None  # moved to the new price at their next renewal


def test_a_scheduled_price_change_can_be_cancelled_once(world):
    p = plan("basic", price="100.00")
    when = (timezone.now() + timedelta(days=5)).isoformat()
    change = price(world, p, price="90.00", effective_at=when).json()["data"]
    cancel = root(world).post(f"{B}platform/plans/{p.pk}/price-changes/{change['id']}/cancel/")
    assert cancel.status_code == 200 and cancel.json()["data"]["state"] == "cancelled"
    assert root(world).post(f"{B}platform/plans/{p.pk}/price-changes/{change['id']}/cancel/").status_code == 403
    PlanPriceChange.objects.filter(pk=change["id"]).update(effective_at=timezone.now() - timedelta(minutes=1))
    services.run_cycle()
    p.refresh_from_db()
    assert p.price == Decimal("100.00")


def test_price_changes_need_a_reason_and_valid_numbers(world):
    p = plan("basic", price="100.00")
    assert root(world).post(f"{B}platform/plans/{p.pk}/price/", {"price": "90"}, format="json").status_code == 400
    assert price(world, p, price="-1").status_code == 400
    assert price(world, p, price="100.00").json()["error"]["code"] == "no_change"
    assert client_for(world["admin_a"], "alpha").post(f"{B}platform/plans/{p.pk}/price/", {"price": "1", "reason": "x"}, format="json").status_code in (403, 404)


# ---- plans: availability, archive, delete -----------------------------------------------------------------------------
def test_deactivated_and_archived_plans_cannot_be_chosen_but_subscribers_continue(world):
    p, other = plan("old", price="100.00"), plan("new", price="200.00")
    give(world["a"], p)
    r = root(world)
    assert r.post(f"{B}platform/plans/{p.pk}/deactivate/").json()["data"]["status"] == "inactive"
    expire_trial(world["b"])
    c = real_client(world["admin_b"], "bravo")
    assert c.post(B + "change-plan/", {"plan_id": p.pk, "interval": "month"}, format="json").json()["error"]["code"] == "plan_unavailable"
    assert services.is_operational(sub_of(world["a"])) and sub_of(world["a"]).plan == p
    assert r.post(f"{B}platform/plans/{p.pk}/archive/").json()["data"]["status"] == "archived"
    assert all(x["id"] != p.pk for x in r.get(P).json()["data"]["results"])
    assert [x["id"] for x in r.get(P, {"archived": "1"}).json()["data"]["results"]] == [p.pk]
    assert r.post(f"{B}platform/plans/{p.pk}/activate/").json()["error"]["code"] == "plan_archived"
    assert r.post(f"{B}platform/plans/{p.pk}/restore/").json()["data"]["status"] == "inactive"
    assert r.post(f"{B}platform/plans/{p.pk}/activate/").json()["data"]["status"] == "active" and other.is_active
    reg = r.post("/api/v1/platform/restaurants/", {"name": "N", "slug": "nn", "admin_full_name": "A B", "admin_email": "nn@x.com", "plan": p.pk}, format="json")
    assert reg.status_code == 201
    r.post(f"{B}platform/plans/{p.pk}/archive/")
    bad = r.post("/api/v1/platform/restaurants/", {"name": "M", "slug": "mm", "admin_full_name": "A B", "admin_email": "mm@x.com", "plan": p.pk}, format="json")
    assert bad.status_code == 400  # an archived plan cannot be given to a new restaurant


def test_only_an_unused_plan_can_be_deleted_and_only_when_confirmed(world):
    unused, used = plan("scratch"), plan("busy", price="100.00")
    give(world["a"], used)
    r = root(world)
    assert r.delete(f"{P}{unused.pk}/", {}, format="json").json()["error"]["code"] == "confirmation_required"
    assert r.delete(f"{P}{unused.pk}/", {"confirm": "wrong"}, format="json").status_code == 403
    assert r.delete(f"{P}{unused.pk}/", {"confirm": "scratch"}, format="json").status_code == 204
    assert not SubscriptionPlan.objects.filter(pk=unused.pk).exists()
    blocked = r.delete(f"{P}{used.pk}/", {"confirm": "busy"}, format="json")
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "plan_in_use" and blocked.json()["error"]["details"]["alternative"] == "archive"
    assert blocked.json()["error"]["details"]["impact"]["subscribers"] == 1 and SubscriptionPlan.objects.filter(pk=used.pk).exists()
    repriced = plan("repriced")
    price(world, repriced, price="5.00")
    assert r.delete(f"{P}{repriced.pk}/", {"confirm": "repriced"}, format="json").status_code == 403  # price history is kept: archive instead


# ---- plans: migration -------------------------------------------------------------------------------------------------
def test_migration_previews_then_moves_only_those_who_fit_and_never_deletes_anything(world):
    old, new = plan("old", price="100.00", max_branches=5), plan("new", price="150.00", max_branches=2, entitlements={"pos": True})
    give(world["a"], old)  # two branches: fits
    give(world["b"], old)
    from apps.tenants.models import Branch
    for n in range(2):
        Branch.unscoped.create(restaurant=world["b"], name=f"Extra {n}", code=f"X{n}")  # three branches: does not fit the new plan
    r = root(world)
    url = f"{B}platform/plans/{old.pk}/migrate/"
    preview = r.post(url, {"to_plan_id": new.pk, "mode": "now"}, format="json").json()["data"]
    assert preview["movable"] == 1 and preview["blocked"] == 1 and "payroll" in preview["features"]["removed"]
    assert {s["restaurant"]: s["can_move"] for s in preview["subscribers"]} == {"Alpha": True, "Bravo": False}
    assert sub_of(world["a"]).plan == old  # a preview changes nothing
    assert r.post(url, {"to_plan_id": new.pk, "mode": "now", "preview": False}, format="json").status_code == 403  # a reason is needed
    done = r.post(url, {"to_plan_id": new.pk, "mode": "now", "preview": False, "reason": "Retiring Old"}, format="json").json()["data"]
    assert done["moved"] == 1 and done["skipped"][0]["restaurant"] == "Bravo"
    assert sub_of(world["a"]).plan == new and sub_of(world["b"]).plan == old and world["b"].branches.count() == 3
    later = plan("later", price="90.00", max_branches=5)
    r.post(f"{B}platform/plans/{old.pk}/migrate/", {"to_plan_id": later.pk, "mode": "at_renewal", "preview": False, "reason": "Next period"}, format="json")
    assert sub_of(world["b"]).pending_plan == later and sub_of(world["b"]).plan == old
    assert r.get(f"{B}platform/plans/migrations/").json()["data"][0]["reason"] == "Next period"
    inactive = plan("closed", is_active=False)
    assert r.post(url, {"to_plan_id": inactive.pk, "preview": False, "reason": "x"}, format="json").status_code == 403


def test_plan_performance_uses_real_subscriptions_and_payments(world):
    p = plan("basic", price="100.00", annual_price=Decimal("1000.00"))
    give(world["a"], p)
    give(world["b"], p, interval="year")
    TenantSubscription.objects.filter(restaurant__in=[world["a"], world["b"]]).update(agreed_price=None, agreed_interval="")
    expire_trial(world["a"])
    _, _, pay = start_payment(world, p)
    confirm(pay["id"])
    services.settle_payment(pay["id"])
    row = next(x for x in root(world).get(B + "platform/plans/performance/").json()["data"]["plans"] if x["slug"] == "basic")
    assert row["active"] == 2 and Decimal(row["monthly_recurring"]) == Decimal("100.00") + Decimal("83.33")
    assert Decimal(row["revenue_30_days"]) == Decimal("100.00") and row["share"] == 100.0


# ---- companies --------------------------------------------------------------------------------------------------------
@pytest.fixture
def pages(tmp_path, settings):
    from apps.core import spa

    index = tmp_path / "spa_index.html"
    index.write_text('<html><head><title>App</title><!--runtime-config--></head><body><div id="root"></div></body></html>', encoding="utf-8")
    settings.SPA_INDEX = index
    spa._cache.update(mtime=None, html="")


def company(world, slug, action, **body):
    return root(world).post(f"/api/v1/platform/restaurants/{world[slug].pk}/{action}/", body, format="json")


def test_suspending_needs_a_reason_and_closes_every_way_in_without_touching_data(world, pages):
    assert company(world, "a", "suspend").status_code == 400
    done = company(world, "a", "suspend", reason="Complaint under review")
    assert done.status_code == 200 and done.json()["data"]["status"] == "suspended"
    cashier = real_client(world["cashier_a1"], "alpha")  # signed in before? the tenant is closed to everyone now
    api = cashier.get("/api/v1/orders/")
    assert api.status_code == 403 and api.json()["error"]["code"] == "restaurant_suspended" and "text/html" not in api["Content-Type"]
    assert real_client(world["admin_a"], "alpha").get(B + "subscription/").status_code == 403  # the administrator is closed out too
    assert TenantClient(HTTP_HOST=host("alpha")).post("/api/v1/auth/login/", {"email": "cash1@a.com", "password": "x"}, format="json").status_code == 403
    page = TenantClient(HTTP_HOST=host("alpha")).get("/menu")
    body = page.content.decode()
    assert page.status_code == 503 and 'name="tenant-status" content="suspended"' in body and "Alpha" not in body and "Complaint" not in body
    assert TenantClient(HTTP_HOST=host("alpha")).get("/sitemap.xml").status_code == 403  # only the page, nothing about the restaurant
    assert world["a"].branches.count() == 2 and company(world, "b", "suspend", reason="x").status_code == 200
    assert real_client(world["cashier_a1"], "alpha") is not None and Restaurant.objects.get(pk=world["a"].pk).status_reason == "Complaint under review"


def test_activating_never_overrides_an_unpaid_subscription(world):
    expire_trial(world["a"])
    company(world, "a", "suspend", reason="Review")
    r = company(world, "a", "activate")
    data = r.json()["data"]
    assert data["status"] == "active" and data["subscription_operational"] is False and "subscription" in data["note"]
    assert real_client(world["cashier_a1"], "alpha").get("/api/v1/orders/").json()["error"]["code"] == "subscription_inactive"
    assert company(world, "a", "activate").status_code == 400  # it is already active


def test_deleting_is_soft_confirmed_listed_separately_and_reversible(world, pages):
    assert company(world, "a", "delete", reason="Closed down").status_code == 400  # type the slug to confirm
    assert company(world, "a", "delete", confirm="alpha").status_code == 400  # and give a reason
    assert company(world, "a", "delete", reason="Closed down", confirm="alpha").status_code == 200
    r = root(world)
    assert all(x["slug"] != "alpha" for x in r.get("/api/v1/platform/restaurants/").json()["data"]["results"])
    deleted = r.get("/api/v1/platform/restaurants/", {"status": "deleted"}).json()["data"]["results"]
    assert [x["slug"] for x in deleted] == ["alpha"] and deleted[0]["status_reason"] == "Closed down" and deleted[0]["deleted_at"]
    api = real_client(world["admin_a"], "alpha").get("/api/v1/orders/")
    assert api.status_code == 410 and api.json()["error"]["code"] == "restaurant_deleted"
    page = TenantClient(HTTP_HOST=host("alpha")).get("/")
    assert page.status_code == 410 and 'content="deleted"' in page.content.decode()
    assert world["a"].branches.count() == 2 and SubscriptionPayment.objects.count() == 0 and TenantSubscription.objects.filter(restaurant=world["a"]).exists()
    assert company(world, "a", "suspend", reason="x").status_code == 400  # a deleted company is restored first
    back = company(world, "a", "restore")
    assert back.json()["data"]["status"] == "suspended" and back.json()["data"]["deleted_at"] is None
    assert company(world, "a", "activate").json()["data"]["status"] == "active"
    assert [h["to"] for h in r.get(f"/api/v1/platform/restaurants/{world['a'].pk}/history/").json()["data"]] == ["active", "suspended", "deleted"]
    assert CompanyStatusHistory.objects.filter(restaurant=world["a"]).count() == 3
    with pytest.raises(PermissionError):
        CompanyStatusHistory.objects.first().delete()


def test_only_the_platform_administrator_manages_companies(world):
    for who, slug in (("admin_a", None), ("admin_a", "alpha"), ("cashier_a1", "alpha")):
        for action in ("suspend", "delete", "restore", "activate"):
            r = client_for(world[who], slug).post(f"/api/v1/platform/restaurants/{world['a'].pk}/{action}/", {"reason": "x", "confirm": "alpha"}, format="json")
            assert r.status_code in (403, 404), (who, action)
    assert Restaurant.objects.get(pk=world["a"].pk).status == "active"


def test_realtime_connections_are_refused_for_a_suspended_company(world):
    from apps.accounts.services import issue_tokens
    from apps.qrmenu.realtime import authenticate_ws

    token = issue_tokens(world["cashier_a1"])["access"]
    assert authenticate_ws(token, world["a"]) is not None
    company(world, "a", "suspend", reason="Review")
    assert authenticate_ws(token, Restaurant.objects.get(pk=world["a"].pk)) is None
