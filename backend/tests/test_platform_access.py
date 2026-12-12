"""The secret address of the platform administration: issuing, using, rotating at logout, and everything that must stay shut."""
import re
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.accounts import platform_access as pa
from apps.accounts.models import PlatformAccessKey, User

from .conftest import PW, TenantClient

ISSUE = "/api/v1/auth/platform-access/"


@pytest.fixture(autouse=True)
def _on(settings):
    cache.clear()
    settings.PLATFORM_ACCESS_ENFORCED = True
    settings.MFA_ENFORCEMENT = False


def anon():
    return TenantClient(HTTP_HOST="platform.test")


def new_secret(c=None):
    r = (c or anon()).post(ISSUE, {}, format="json")
    assert r.status_code == 200, r.content
    return r.data["data"]["secret"]


def login(secret, email="root@x.com", password=PW):
    c = anon()
    r = c.post(f"/{secret}/api/v1/auth/login/", {"email": email, "password": password}, format="json")
    return c, r


def signed_in(world, secret=None):
    secret = secret or new_secret()
    c, r = login(secret)
    assert r.status_code == 200, r.content
    tokens = r.data["data"] if "data" in r.data else r.data
    c.credentials(HTTP_AUTHORIZATION="Bearer " + tokens["access"])
    return c, secret, tokens


# ---- issuing ----------------------------------------------------------------------------------------------------------
def test_the_server_issues_a_32_character_alphanumeric_secret_and_keeps_only_a_hash(db):
    s = new_secret()
    assert len(s) == 32 and re.fullmatch(r"[A-Za-z0-9]{32}", s)
    row = PlatformAccessKey.objects.get()
    assert row.key_hash == pa.digest(s) and s not in row.key_hash and s not in str(row.__dict__)
    assert row.expires_at > timezone.now() and row.revoked_at is None and row.user_id is None


def test_secrets_are_unique_and_come_from_a_cryptographic_source(db, monkeypatch):
    seen = {new_secret() for _ in range(8)}
    assert len(seen) == 8
    import secrets as real

    original, calls = real.choice, []
    monkeypatch.setattr(pa.secrets, "choice", lambda seq: (calls.append(1), original(seq))[1])
    cache.clear()
    new_secret()
    assert len(calls) == 32  # one draw from the OS random source per character
    assert "random." not in open(pa.__file__, encoding="utf-8").read().replace("secrets.", "")  # no use of the predictable random module


def test_issuing_is_rate_limited_capped_and_refused_to_restaurants(db, monkeypatch):
    for _ in range(10):
        assert anon().post(ISSUE, {}, format="json").status_code == 200
    assert anon().post(ISSUE, {}, format="json").status_code == 429  # 10 per hour per visitor
    cache.clear()
    monkeypatch.setattr(pa, "MAX_PENDING", 3)
    PlatformAccessKey.objects.all().delete()
    for _ in range(3):
        new_secret()
    assert anon().post(ISSUE, {}, format="json").status_code == 429  # unused keys are capped
    cache.clear()
    assert TenantClient(HTTP_HOST="alpha.platform.test").post(ISSUE, {}, format="json").status_code == 404


def test_the_answer_is_never_cached_and_the_secret_is_not_in_logs(db, caplog):
    r = anon().post(ISSUE, {}, format="json")
    assert r["Cache-Control"] == "no-store"
    secret = r.data["data"]["secret"]
    anon().get(f"/{secret}/api/v1/platform/public/settings/")
    assert secret not in caplog.text
    from apps.core.logfilters import RedactSecrets
    import logging

    rec = logging.LogRecord("x", 20, "", 0, "Not Found: %s", (f"/{secret}/api/v1/x",), None)
    RedactSecrets().filter(rec)
    assert secret not in rec.getMessage() and "/[secret]/" in rec.getMessage()


# ---- using ------------------------------------------------------------------------------------------------------------
def test_the_administration_exists_only_under_a_live_secret(world):
    root_token = signed_in(world)[2]["access"]
    plain = anon()
    plain.credentials(HTTP_AUTHORIZATION="Bearer " + root_token)  # even a valid administrator token
    for path in ("/api/v1/platform/dashboard/", "/api/v1/platform/restaurants/", "/api/v1/billing/platform/analytics/", "/api/v1/payments/platform/withdrawals/",
                 "/api/v1/platform/admins/", "/api/v1/platform/data/people/", "/api/v1/auth/me/", "/api/v1/system/backups/"):
        assert plain.get(path).status_code == 404, path
    assert plain.post("/api/v1/auth/login/", {"email": "root@x.com", "password": PW}, format="json").status_code == 404
    for page in ("/admin", "/admin/restaurants", "/login", "/forgot-password"):
        assert plain.get(page).status_code == 404, page


def test_public_parts_of_the_platform_host_keep_working(db):
    c = anon()
    assert c.get("/api/v1/platform/public/settings/").status_code == 200
    assert c.get("/api/v1/system/health/").status_code == 404  # the administration's health page is not public
    assert c.post("/api/v1/system/cron/ping/", {}, format="json").status_code in (401, 404)  # reaches the cron view (bearer secret), not the secret-address wall
    assert c.post("/api/v1/payments/webhooks/simulated/", b"{}", content_type="application/json").status_code == 401  # reaches the webhook (bad signature)
    assert c.get("/").status_code in (200, 404) and c.get("/pricing").status_code in (200, 404)
    assert c.get("/features").status_code != 500


def test_an_active_secret_serves_login_and_every_administration_route(world):
    c, secret, _ = signed_in(world)
    for path in ("platform/dashboard/", "platform/restaurants/", "platform/plans/", "platform/audit-logs/", "platform/admins/", "platform/data/people/", "billing/platform/analytics/",
                 "billing/platform/plans/performance/", "payments/platform/withdrawals/", "auth/me/", "platform/settings/"):
        assert c.get(f"/{secret}/api/v1/{path}").status_code == 200, path
    page = c.get(f"/{secret}/login")
    assert page.status_code in (200, 404)  # the page view exists; in this build-less test environment the app files may be absent
    r = c.get(f"/{secret}/api/v1/platform/dashboard/")
    assert r["Referrer-Policy"] == "no-referrer" and r["Cache-Control"] == "no-store" and "noindex" in r["X-Robots-Tag"] and r["X-Frame-Options"] == "DENY"


@pytest.mark.parametrize("how", ["unknown", "expired", "revoked"])
def test_unknown_expired_and_revoked_secrets_are_a_plain_404(db, how):
    s = new_secret()
    if how == "unknown":
        s = "a8Kp92LmQx7Nw4BcT5Yz1Rj6Hd3Fs9Vb"
    elif how == "expired":
        PlatformAccessKey.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    else:
        PlatformAccessKey.objects.update(revoked_at=timezone.now())
    for url in (f"/{s}/api/v1/platform/public/settings/", f"/{s}/api/v1/auth/login/", f"/{s}/login", f"/{s}/admin"):
        r = anon().post(url, {}, format="json") if "login/" in url and "api" in url else anon().get(url)
        assert r.status_code == 404, (how, url)
    r = anon().get(f"/{s}/api/v1/platform/public/settings/")
    assert s not in r.content.decode()  # the answer does not echo the secret


# ---- rotation at logout -----------------------------------------------------------------------------------------------
def test_logout_kills_the_address_the_tokens_and_a_new_activation_gives_a_new_one(world):
    c, old, tokens = signed_in(world)
    assert c.get(f"/{old}/api/v1/platform/dashboard/").status_code == 200
    assert c.post(f"/{old}/api/v1/auth/logout/", {}, format="json").status_code == 200
    # the old address is gone, for the same browser and for anyone else
    assert c.get(f"/{old}/api/v1/platform/dashboard/").status_code == 404
    assert anon().get(f"/{old}/api/v1/platform/public/settings/").status_code == 404
    assert PlatformAccessKey.objects.get(key_hash=pa.digest(old)).revoked_at is not None
    # the old tokens are dead too (also on a new address)
    fresh = new_secret()
    stale = anon()
    stale.credentials(HTTP_AUTHORIZATION="Bearer " + tokens["access"])
    assert stale.get(f"/{fresh}/api/v1/platform/dashboard/").status_code == 401
    again = anon().post(f"/{fresh}/api/v1/auth/token/refresh/", {"refresh": tokens["refresh"]}, format="json")
    if again.status_code == 200:  # a refresh may still be answered, but what it hands out is rejected: the session was invalidated
        stale.credentials(HTTP_AUTHORIZATION="Bearer " + (again.data["data"] if "data" in again.data else again.data)["access"])
        assert stale.get(f"/{fresh}/api/v1/platform/dashboard/").status_code == 401
    # signing in again needs the new address and works there
    c2, r = login(fresh)
    assert r.status_code == 200 and fresh != old
    assert login(old)[1].status_code == 404


def test_a_key_belongs_to_the_administrator_who_signed_in_through_it(world):
    other = User.objects.create_user("other@x.com", PW, is_platform_admin=True, email_verified=True)
    c, secret, _ = signed_in(world)
    key = PlatformAccessKey.objects.get(key_hash=pa.digest(secret))
    assert key.user_id == world["platform"].pk and key.expires_at > timezone.now() + timedelta(hours=11)
    c2, r = login(secret, "other@x.com")
    c2.credentials(HTTP_AUTHORIZATION="Bearer " + (r.data["data"] if "data" in r.data else r.data)["access"])
    assert c2.get(f"/{secret}/api/v1/platform/dashboard/").status_code == 403  # somebody else's address is not usable with another account
    assert other.pk != key.user_id


def test_binding_is_atomic_and_never_rebinds(world):
    secret = new_secret()
    key = pa.lookup(secret)
    other = User.objects.create_user("o2@x.com", PW, is_platform_admin=True, email_verified=True)
    token = pa.set_current(key)
    try:
        pa.bind(world["platform"])
        pa.bind(other)  # a second sign-in through the same address does not take it over
    finally:
        pa.reset_current(token)
    assert PlatformAccessKey.objects.get(pk=key.pk).user_id == world["platform"].pk


# ---- the secret is not the sign-in ---------------------------------------------------------------------------------------
def test_knowing_the_secret_is_not_enough(world):
    s = new_secret()
    c = anon()
    assert c.get(f"/{s}/api/v1/platform/dashboard/").status_code == 401  # no sign-in
    assert login(s, "root@x.com", "wrong-password-123")[1].status_code == 401
    for _ in range(12):
        login(s, "root@x.com", "wrong-password-123")
    assert login(s)[1].status_code in (401, 429)  # the existing lockout applies


def test_tenant_administrators_never_become_platform_administrators(world):
    s = new_secret()
    assert login(s, "admin@a.com")[1].status_code == 401  # cannot sign in on the administration
    tenant = TenantClient(HTTP_HOST="alpha.platform.test")
    r = tenant.post("/api/v1/auth/login/", {"email": "admin@a.com", "password": PW}, format="json")
    assert r.status_code == 200
    token = (r.data["data"] if "data" in r.data else r.data)["access"]
    c = anon()
    c.credentials(HTTP_AUTHORIZATION="Bearer " + token)
    assert c.get(f"/{s}/api/v1/platform/dashboard/").status_code in (401, 403)  # a restaurant token does not open the administration
    assert TenantClient(HTTP_HOST="alpha.platform.test").get(f"/{s}/api/v1/platform/dashboard/").status_code in (401, 403, 404)


def test_restaurant_pages_and_apis_are_untouched_by_the_secret_rules(world):
    t = TenantClient(HTTP_HOST="alpha.platform.test")
    assert t.get("/api/v1/catalog/public/site/").status_code == 200
    assert t.get("/login").status_code in (200, 404)  # a restaurant's own login page is not hidden
    assert TenantClient(HTTP_HOST="platform.test").get("/alpha/api/v1/catalog/public/site/").status_code == 200


def test_with_enforcement_off_old_behaviour_is_unchanged(world, settings):
    settings.PLATFORM_ACCESS_ENFORCED = False
    assert anon().post("/api/v1/auth/login/", {"email": "root@x.com", "password": PW}, format="json").status_code == 200
