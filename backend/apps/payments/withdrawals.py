"""Withdrawals (Monime payouts) for restaurants and for the platform.

Rules this module keeps:
* A restaurant withdraws only from its own Monime account; the platform only from its own. Credentials come from ``get_provider``.
* The server checks the live balance itself; the amount, owner and destination are never taken from a trusted client total.
* Nothing is "completed" because we asked: only the provider's status (read back from Monime, never from the webhook body) completes or fails it.
* A withdrawal is saved first and submitted with its own reference as Idempotency-Key, so a retry after a timeout can never pay twice.
* Rows are never deleted. The destination account number is stored encrypted and shown masked.
"""
import logging
import re
import secrets
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from apps.core.models import audit

from .models import Withdrawal
from .providers import ProviderError, get_provider
from .vault import seal, unseal

log = logging.getLogger(__name__)
CENT = Decimal("0.01")
MIN_AMOUNT = Decimal("1.00")


def _provider(restaurant):
    try:
        p = get_provider(restaurant=restaurant)
    except ProviderError as exc:
        raise serializers.ValidationError({"detail": str(exc) if restaurant else "The platform's Monime account is not configured."})
    if not p.supports_payouts:
        raise serializers.ValidationError({"detail": "Withdrawals are not available with this payment provider."})
    return p


def _source_account(restaurant):
    if restaurant is None:
        return ""
    acc = getattr(restaurant, "payment_account", None)
    return acc.financial_account_id if acc else ""


def balance_of(restaurant):
    """Live available balance of the owner's Monime account, or None when it cannot be read right now."""
    try:
        return _provider(restaurant).balance(_source_account(restaurant))
    except (ProviderError, serializers.ValidationError):
        return None


def clean_destination(data):
    provider_id = str(data.get("provider_id", "")).strip().lower()
    number = re.sub(r"[\s-]", "", str(data.get("account_number", "")))
    name = str(data.get("account_name", "")).strip()[:120]
    if not re.fullmatch(r"[a-z0-9]{3,20}", provider_id):
        raise serializers.ValidationError({"provider_id": "Enter the bank's code."})
    if not re.fullmatch(r"\d{6,30}", number):
        raise serializers.ValidationError({"account_number": "Enter a valid account number (digits only)."})
    return provider_id, number, name


def withdrawal_json(w):
    return {"id": w.pk, "reference": w.reference, "amount": str(w.amount), "currency": w.currency, "destination_type": w.destination_type,
            "provider_id": w.provider_id, "account": "…" + w.account_hint, "account_name": w.account_name, "status": w.status,
            "failure_code": w.failure_code, "failure_message": w.failure_message, "fees": str(w.fees) if w.fees is not None else None,
            "note": w.note, "requested_at": w.requested_at, "completed_at": w.completed_at,
            "requested_by": w.requested_by.email if w.requested_by_id else None}


def request_withdrawal(*, restaurant, user, amount, destination, note="", request=None):
    amount = Decimal(str(amount)).quantize(CENT)
    if amount < MIN_AMOUNT:
        raise serializers.ValidationError({"amount": f"The smallest withdrawal is {MIN_AMOUNT}."})
    provider_id, number, name = clean_destination(destination)
    provider = _provider(restaurant)
    try:
        available = provider.balance(_source_account(restaurant))
    except ProviderError as exc:
        log.warning("balance check failed: %s", exc)
        raise serializers.ValidationError({"detail": "The balance could not be checked right now. Please try again."})
    if amount > available:
        raise serializers.ValidationError({"amount": f"Only {available} is available to withdraw."})
    with transaction.atomic():
        # one withdrawal at a time per account: a second request while one is still being sent is refused (stops double clicks)
        busy = Withdrawal.objects.select_for_update().filter(restaurant=restaurant, status=Withdrawal.Status.REQUESTED).exists()
        if busy:
            raise serializers.ValidationError({"detail": "A withdrawal is still being sent. Wait a moment."})
        w = Withdrawal.objects.create(restaurant=restaurant, reference="WD" + secrets.token_hex(8).upper(), amount=amount, currency="SLE",
                                      provider_id=provider_id, account_enc=seal(number), account_hint=number[-4:], account_name=name,
                                      note=note[:200], requested_by=user)
    audit("withdrawal.requested", actor=user, restaurant=restaurant, obj=w, metadata={"amount": str(amount), "bank": provider_id, "account": "…" + number[-4:]}, request=request)
    return submit(w)


def submit(w):
    """Send a saved withdrawal to the provider (safe to repeat: the reference is the idempotency key)."""
    if w.status != Withdrawal.Status.REQUESTED:
        return w
    provider = _provider(w.restaurant)
    dest = {"type": "bank", "providerId": w.provider_id, "accountNumber": unseal(w.account_enc)}
    try:
        w.provider_ref = provider.create_payout(reference=w.reference, amount=w.amount, currency=w.currency, destination=dest, source_account=_source_account(w.restaurant))
        w.status = Withdrawal.Status.PROCESSING
    except ProviderError as exc:
        if str(exc).startswith("Monime HTTP 4"):  # Monime definitively refused it: nothing was sent
            w.status, w.failure_code, w.failure_message = Withdrawal.Status.FAILED, "refused", "The payment provider refused the withdrawal."
            log.warning("withdrawal %s refused: %s", w.reference, exc)
        else:  # unknown outcome: stays REQUESTED and is retried with the same key by the reconcile job
            log.warning("withdrawal %s not confirmed yet: %s", w.reference, exc)
    w.save()
    audit(f"withdrawal.{w.status}", restaurant=w.restaurant, obj=w, metadata={"amount": str(w.amount)})
    return w


def settle(w):
    """Ask the provider what really happened and record it. Final withdrawals are left alone."""
    if w.status == Withdrawal.Status.REQUESTED and not w.provider_ref:
        return submit(w)
    if w.status != Withdrawal.Status.PROCESSING:
        return w
    try:
        remote = _provider(w.restaurant).fetch_payout(w.provider_ref)
    except (ProviderError, serializers.ValidationError) as exc:
        log.warning("payout check failed for %s: %s", w.reference, exc)
        return w
    if remote.status == "processing":
        return w
    w.status = Withdrawal.Status.COMPLETED if remote.status == "completed" else Withdrawal.Status.FAILED
    w.failure_code, w.failure_message, w.fees = remote.failure_code, remote.failure_message, remote.fees
    w.completed_at = timezone.now()
    w.save()
    audit(f"withdrawal.{w.status}", restaurant=w.restaurant, obj=w, metadata={"amount": str(w.amount), "code": w.failure_code})
    return w


def on_payout_event(provider_ref, restaurant=None):
    """A payout webhook is only a hint: the payout is looked up by its id (within the right owner) and read back from the provider."""
    w = Withdrawal.objects.filter(provider_ref=provider_ref, restaurant=restaurant).first()
    return settle(w) if w else None


def reconcile(now=None):
    """Cron: retry unsent withdrawals and re-check the ones still processing."""
    now = now or timezone.now()
    n = 0
    for w in Withdrawal.objects.filter(status__in=[Withdrawal.Status.REQUESTED, Withdrawal.Status.PROCESSING], requested_at__lte=now - timedelta(minutes=2)).select_related("restaurant")[:100]:
        settle(w)
        n += 1
    return n
