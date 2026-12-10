"""Per-restaurant Monime accounts (encrypted, isolated) and withdrawals."""
import base64
import hashlib
import hmac
import json
import time
from decimal import Decimal

import pytest
from django.core.cache import cache

from apps.payments import providers, withdrawals
from apps.payments.models import PaymentAccount, Withdrawal
from apps.payments.providers import ProviderError, SimulatedProvider

from .conftest import client_for


@pytest.fixture(autouse=True)
def _clean(settings):
    cache.clear()
    settings.MFA_ENFORCEMENT = False


ACC = "/api/v1/payments/account/"
WD = "/api/v1/payments/withdrawals/"
TOKEN, SPACE, SECRET = "mon_test_token_ABCDEFGH1234", "spc-alpha-123", "w" * 40


def sign(secret, body: bytes):
    ts = str(int(time.time()))
    return f"t={ts},v1=" + base64.b64encode(hmac.new(secret.encode(), ts.encode() + b"_" + body, hashlib.sha256).digest()).decode()


@pytest.fixture
def monime(monkeypatch):
    """A fake Monime: records what was sent and answers like the documented API."""
    calls = []
    state = {"balance": 50000, "payout": "processing", "fail_connect": False}

    def fake(self, method, path, payload=None, idempotency_key="", timeout=20, attempts=None):
        calls.append((self.creds.space_id, method, path, payload, idempotency_key))
        if self.creds.token != TOKEN and self.creds.token != "other_token_000000000":
            raise ProviderError("Monime HTTP 401")
        if path.startswith("/financial-accounts"):
            if state["fail_connect"]:
                raise ProviderError("Monime unreachable or returned invalid data")
            return [{"id": "fac-1", "name": "Main account", "currency": "SLE", "balance": {"available": {"currency": "SLE", "value": state["balance"]}}}]
        if method == "POST" and path == "/payouts":
            return {"id": "pyt-" + idempotency_key[-6:].lower(), "status": "pending"}
        if method == "GET" and path.startswith("/payouts/"):
            if state["payout"] == "failed":
                return {"id": path[-10:], "status": "failed", "failureDetail": {"code": "fund_insufficient", "message": "no funds"}}
            return {"id": path[-10:], "status": state["payout"], "fees": []}
        raise AssertionError(path)

    monkeypatch.setattr(providers.MonimeProvider, "_request", fake)
    return calls, state


def connect(world, **over):
    body = {"access_token": TOKEN, "space_id": SPACE, "webhook_secret": SECRET, **over}
    return client_for(world["admin_a"], "alpha").put(ACC, body, format="json")


def test_a_restaurant_connects_its_own_account_and_secrets_never_come_back(world, monime):
    r = connect(world)
    assert r.status_code == 200, r.content
    d = r.data["data"]
    assert d["configured"] and d["verified_at"] and d["token_hint"] == "…1234" and d["webhook_secret_set"]
    assert TOKEN not in r.content.decode() and SECRET not in r.content.decode()
    assert d["webhook_url"].endswith(f"/api/v1/payments/webhooks/monime/{PaymentAccount.objects.get().webhook_token}/")
    acc = PaymentAccount.objects.get()
    assert TOKEN not in acc.access_token_enc and SECRET not in acc.webhook_secret_enc and acc.access_token_enc.startswith("gAAAA")  # encrypted at rest
    got = client_for(world["admin_a"], "alpha").get(ACC)
    assert TOKEN not in got.content.decode() and got.data["data"]["space_id"] == SPACE
    from apps.core.models import AuditLog

    assert TOKEN not in str(list(AuditLog.objects.filter(action="payment_account.updated").values("metadata")))


def test_only_the_administrator_can_see_or_change_it_and_bad_credentials_are_not_saved(world, monime):
    for who in ("cashier_a1", "mgr_a1", "cust_a"):
        assert client_for(world[who], "alpha").put(ACC, {"access_token": TOKEN, "space_id": SPACE}, format="json").status_code == 403
        assert client_for(world[who], "alpha").get(ACC).status_code == 403
    assert connect(world, access_token="not-the-token-123456").status_code == 400
    assert not PaymentAccount.objects.exists()
    assert connect(world, webhook_secret="short").status_code == 400
    assert not PaymentAccount.objects.exists()


def test_rotating_keeps_what_is_not_replaced_and_updates_the_hint(world, monime):
    connect(world)
    old = PaymentAccount.objects.get().webhook_token
    r = client_for(world["admin_a"], "alpha").put(ACC, {"access_token": "other_token_000000000"}, format="json")
    assert r.status_code == 200 and r.data["data"]["token_hint"] == "…0000" and r.data["data"]["rotated_at"]
    acc = PaymentAccount.objects.get()
    assert acc.webhook_token == old and acc.space_id == SPACE and acc.webhook_secret_enc  # secret and address were kept


def test_each_restaurant_pays_into_its_own_account_and_never_the_platforms(world, monime, settings):
    settings.PAYMENT_PROVIDER = "monime"
    settings.MONIME_ACCESS_TOKEN, settings.MONIME_SPACE_ID, settings.MONIME_WEBHOOK_SECRET = "platform_tok_0000000", "spc-platform", "p" * 40
    assert not providers.online_payments_available(world["a"])  # nothing connected yet: it does not fall back to the platform account
    with pytest.raises(ProviderError):
        providers.get_provider(restaurant=world["a"])
    connect(world)
    p = providers.get_provider(restaurant=world["a"])
    assert p.creds.space_id == SPACE and p.creds.token == TOKEN
    assert providers.online_payments_available(world["a"])
    assert not providers.online_payments_available(world["b"])  # bravo has not connected its own
    assert providers.get_provider().creds.space_id == "spc-platform"  # subscriptions still use the platform's account
    acc = PaymentAccount.objects.get()
    acc.is_active = False
    acc.save()
    assert not providers.online_payments_available(world["a"])


def test_the_restaurants_webhook_checks_its_own_secret_and_address(world, monime, settings):
    settings.PAYMENT_PROVIDER = "monime"
    connect(world)
    tok = PaymentAccount.objects.get().webhook_token
    c = client_for(world["admin_a"], "alpha")
    body = json.dumps({"event": {"id": "wke-1", "name": "checkout_session.completed"}, "object": {"id": "cks-1"}}).encode()
    url = f"/api/v1/payments/webhooks/monime/{tok}/"
    assert c.post(url, data=body, content_type="application/json", HTTP_MONIME_SIGNATURE=sign("x" * 40, body)).status_code == 401
    assert c.post(url, data=body, content_type="application/json").status_code == 401
    assert c.post(url, data=body, content_type="application/json", HTTP_MONIME_SIGNATURE=sign(SECRET, body)).status_code == 200
    assert c.post("/api/v1/payments/webhooks/monime/unknown-token/", data=body, content_type="application/json", HTTP_MONIME_SIGNATURE=sign(SECRET, body)).status_code == 404


def test_a_withdrawal_is_checked_against_the_balance_and_completes_only_when_the_provider_says_so(world, monime):
    calls, state = monime
    connect(world)
    c = client_for(world["admin_a"], "alpha")
    body = {"amount": "100.00", "provider_id": "slb001", "account_number": "003000000000001042", "account_name": "Alpha Ltd"}
    assert c.post(WD, {**body, "amount": "999999"}, format="json").status_code == 400  # more than the 500.00 in the account
    from django.conf import settings as dj

    dj.PAYMENT_PROVIDER = "monime"
    try:
        r = c.post(WD, body, format="json")
        assert r.status_code == 201, r.content
        w = Withdrawal.objects.get()
        assert w.status == "processing" and w.restaurant == world["a"] and w.provider_ref.startswith("pyt-")
        assert r.data["data"]["account"] == "…1042" and "003000000000001042" not in r.content.decode()
        assert "003000000000001042" not in w.account_enc  # encrypted at rest
        post = next(x for x in calls if x[2] == "/payouts")
        assert post[0] == SPACE and post[3]["amount"] == {"currency": "SLE", "value": 10000} and post[3]["destination"]["accountNumber"] == "003000000000001042"
        assert post[4] == w.reference  # idempotency key: a retry cannot pay twice
        assert c.post(f"{WD}{w.pk}/refresh/").data["data"]["status"] == "processing"  # still not completed: the provider has not said so
        state["payout"] = "completed"
        assert c.post(f"{WD}{w.pk}/refresh/").data["data"]["status"] == "completed"
        w.refresh_from_db()
        assert w.completed_at
    finally:
        dj.PAYMENT_PROVIDER = "simulated"


def test_a_failed_payout_records_why_and_a_payout_webhook_only_prompts_a_check(world, monime, settings):
    calls, state = monime
    settings.PAYMENT_PROVIDER = "monime"
    connect(world)
    w = withdrawals.request_withdrawal(restaurant=world["a"], user=world["admin_a"], amount="50", destination={"provider_id": "slb001", "account_number": "123456789"})
    assert w.status == "processing"
    tok = PaymentAccount.objects.get().webhook_token
    state["payout"] = "failed"
    body = json.dumps({"event": {"id": "wke-9", "name": "payout.completed"}, "object": {"id": w.provider_ref, "type": "payout"}, "data": {"status": "completed"}}).encode()
    r = client_for(world["admin_a"], "alpha").post(f"/api/v1/payments/webhooks/monime/{tok}/", data=body, content_type="application/json", HTTP_MONIME_SIGNATURE=sign(SECRET, body))
    assert r.status_code == 200
    w.refresh_from_db()
    assert w.status == "failed" and w.failure_code == "fund_insufficient"  # what Monime says when asked, not what the webhook body claimed
    again = client_for(world["admin_a"], "alpha").post(f"/api/v1/payments/webhooks/monime/{tok}/", data=body, content_type="application/json", HTTP_MONIME_SIGNATURE=sign(SECRET, body))
    assert again.data["data"].get("duplicate")


def test_withdrawals_are_admin_only_and_never_cross_restaurants(world, monime):
    connect(world)
    for who in ("cashier_a1", "mgr_a1"):
        assert client_for(world[who], "alpha").get(WD).status_code == 403
    w = Withdrawal.objects.create(restaurant=world["a"], reference="WDX1", amount=Decimal("5"), provider_id="slb001", account_enc="x", account_hint="1111", provider_ref="pyt-1", status="processing")
    b = client_for(world["admin_b"], "bravo")
    assert b.post(f"{WD}{w.pk}/refresh/").status_code == 404
    assert b.get(WD).data["data"]["withdrawals"] == []


def test_the_platform_withdraws_from_its_own_account_and_restaurants_cannot_see_it(world, settings):
    cache.set(SimulatedProvider.BALANCE_KEY, "300.00")
    root = client_for(world["platform"], None)
    body = {"amount": "100", "provider_id": "slb001", "account_number": "998877665544"}
    r = root.post("/api/v1/payments/platform/withdrawals/", body, format="json")
    assert r.status_code == 201 and Withdrawal.objects.get().restaurant is None
    assert root.post("/api/v1/payments/platform/withdrawals/", {**body, "amount": "5000"}, format="json").status_code == 400
    assert client_for(world["admin_a"], "alpha").post("/api/v1/payments/platform/withdrawals/", body, format="json").status_code in (403, 404)
    assert client_for(world["admin_a"], "alpha").get(WD).data["data"]["withdrawals"] == []
    assert len(root.get("/api/v1/payments/platform/withdrawals/").data["data"]["withdrawals"]) == 1


def test_an_unconfirmed_submission_is_retried_with_the_same_reference_and_a_refusal_is_final(world, settings, monkeypatch):
    sent = []
    outcomes = iter([ProviderError("Monime unreachable or returned invalid data"), None])

    def create(self, *, reference, amount, currency, destination, source_account=""):
        sent.append(reference)
        o = next(outcomes)
        if o:
            raise o
        return "SIMPYT-1"

    monkeypatch.setattr(SimulatedProvider, "create_payout", create)
    w = withdrawals.request_withdrawal(restaurant=None, user=world["platform"], amount="10", destination={"provider_id": "slb001", "account_number": "123456789"})
    assert w.status == "requested" and not w.provider_ref
    Withdrawal.objects.filter(pk=w.pk).update(requested_at=w.requested_at.replace(year=2020))
    assert withdrawals.reconcile() == 1
    w.refresh_from_db()
    assert w.status == "processing" and sent == [w.reference, w.reference]
    monkeypatch.setattr(SimulatedProvider, "create_payout", lambda *a, **k: (_ for _ in ()).throw(ProviderError("Monime HTTP 400")))
    w2 = withdrawals.request_withdrawal(restaurant=None, user=world["platform"], amount="10", destination={"provider_id": "slb001", "account_number": "123456789"})
    assert w2.status == "failed"


def test_destination_and_amount_are_validated(world, monime):
    connect(world)
    c = client_for(world["admin_a"], "alpha")
    good = {"amount": "10", "provider_id": "slb001", "account_number": "123456789"}
    assert c.post(WD, {**good, "amount": "0.5"}, format="json").status_code == 400
    assert c.post(WD, {**good, "account_number": "12ab"}, format="json").status_code == 400
    assert c.post(WD, {**good, "provider_id": "BAD CODE!"}, format="json").status_code == 400
    assert not Withdrawal.objects.exists()
