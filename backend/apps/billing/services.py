"""Subscription rules in one place: entitlements and limits, status changes, invoices, payment confirmation and the billing cycle.

Every other module asks this file; none repeats a plan rule. Definitions used throughout:
* "users" = active staff accounts of the restaurant, administrators included (customers are never counted);
* "branches" = branches that are not suspended;
* a plan without entitlements configured allows every feature, a plan with them allows exactly the ticked ones;
* a restaurant without a plan has no limits.
"""
import calendar
import logging
import secrets
from contextlib import contextmanager
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import APIException

from apps.core.models import audit, next_document_number

from .models import TRANSITIONS, SubscriptionHistory, SubscriptionInvoice, SubscriptionPayment, SubStatus, TenantSubscription

log = logging.getLogger(__name__)
CENT = Decimal("0.01")
BLOCKING = {SubStatus.PAST_DUE, SubStatus.SUSPENDED, SubStatus.EXPIRED, SubStatus.CANCELLED}

# Features that exist in this application. A plan's entitlements are a subset of these codes.
FEATURES = {
    "online_ordering": "Online ordering website", "pos": "Point of sale", "kitchen_display": "Kitchen display", "tables_qr": "Table QR ordering",
    "reservations": "Table reservations", "catering": "Catering requests", "inventory": "Products and inventory", "procurement": "Stock and purchasing",
    "finance": "Expenses and invoices", "payroll": "Payroll", "reports": "Reports and exports", "customers": "Customer directory",
    "website_builder": "Website content and page builder", "mobile_money": "Mobile money payments", "multi_branch": "More than one branch",
}
# URL prefixes of modules that can be switched off by a plan (checked centrally, before the view runs)
FEATURE_PREFIXES = {
    "/api/v1/payroll/": "payroll", "/api/v1/procurement/": "procurement", "/api/v1/finance/": "finance", "/api/v1/catering/": "catering",
    "/api/v1/floor/": "reservations", "/api/v1/qr-menu/": "tables_qr", "/api/v1/reports/": "reports", "/api/v1/cashier/": "pos",
}


class SubscriptionBlocked(APIException):
    status_code = http.HTTP_403_FORBIDDEN

    def __init__(self, code, message, **extra):
        super().__init__(message, code)
        self.extra = {"code": code, **extra}


class PlanLimitReached(SubscriptionBlocked):
    def __init__(self, kind, limit, used, plan_name):
        label = {"branches": "branches", "users": "users"}.get(kind, kind)
        super().__init__("plan_limit_reached", f"Your {plan_name} plan allows {limit} {label} and {used} are in use. Upgrade your plan to add more.",
                         limit_type=kind, limit=limit, used=used, plan=plan_name, action="upgrade_plan")


# ---- time --------------------------------------------------------------------------------------------------------------
def add_months(moment, months):
    index = moment.month - 1 + months
    year, month = moment.year + index // 12, index % 12 + 1
    return moment.replace(year=year, month=month, day=min(moment.day, calendar.monthrange(year, month)[1]))


def period_end(start, interval):
    return add_months(start, 12 if interval == "year" else 1)


def money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


# ---- plans, entitlements, usage ---------------------------------------------------------------------------------------
def subscription_of(restaurant):
    return TenantSubscription.objects.select_related("plan", "pending_plan").filter(restaurant=restaurant).first()


def plan_of(restaurant):
    sub = subscription_of(restaurant)
    return sub.plan if sub and sub.plan_id else restaurant.plan


def price_for(plan, interval):
    """What the plan costs for a billing interval, or None when it is not offered that way."""
    if interval == plan.interval:
        return money(plan.price)
    if interval == "year" and plan.interval == "month" and plan.annual_price is not None:
        return money(plan.annual_price)
    return None


def limits_of(plan):
    return {"branches": plan.max_branches if plan else None, "users": plan.max_users if plan else None}


def usage_of(restaurant):
    from apps.accounts.models import Membership, Role
    from apps.tenants.models import Branch

    return {"branches": Branch.unscoped.filter(restaurant=restaurant).exclude(status="suspended").count(),
            "users": Membership.objects.filter(restaurant=restaurant, is_active=True).exclude(role=Role.CUSTOMER).count()}


def has_feature(restaurant, code):
    plan = plan_of(restaurant)
    if plan is None or not plan.entitlements:
        return True
    return bool(plan.entitlements.get(code))


def entitlements_of(plan):
    on = plan is None or not plan.entitlements
    return {code: (True if on else bool(plan.entitlements.get(code))) for code in FEATURES}


def check_limit(restaurant, kind, adding=1):
    """Raise PlanLimitReached when adding `adding` more of `kind` would pass the plan's limit."""
    plan = plan_of(restaurant)
    limit = limits_of(plan)[kind]
    if limit is None:
        return
    used = usage_of(restaurant)[kind]
    if used + adding > limit:
        raise PlanLimitReached(kind, limit, used, plan.name)


@contextmanager
def limit_guard(restaurant, kind, adding=1):
    """Check a limit and do the work in one transaction, with the subscription row locked, so two requests cannot both squeeze in."""
    with transaction.atomic():
        TenantSubscription.objects.select_for_update().filter(restaurant=restaurant).first()
        check_limit(restaurant, kind, adding)
        yield


def lock_and_check(restaurant, kind, adding=1):
    """For code that is already inside a transaction: lock the subscription row, then check a limit."""
    TenantSubscription.objects.select_for_update().filter(restaurant=restaurant).first()
    check_limit(restaurant, kind, adding)


def require_feature(restaurant, code):
    if not has_feature(restaurant, code):
        raise SubscriptionBlocked("feature_not_in_plan", f"{FEATURES.get(code, code)} is not included in your plan. Upgrade your plan to use it.",
                                  feature=code, action="upgrade_plan")


# ---- operational state ------------------------------------------------------------------------------------------------
def is_operational(sub, now=None):
    """May the restaurant be used right now? Decided from the clock on the server, not from the last time a job ran."""
    now = now or timezone.now()
    if sub is None:
        return True
    if sub.status in BLOCKING:
        return False
    if sub.status == SubStatus.TRIALING:
        return sub.trial_ends_at is None or now < sub.trial_ends_at
    if sub.billing_exempt or sub.current_period_end is None:
        return True
    return now < sub.current_period_end + timedelta(days=settings.BILLING_GRACE_DAYS)


def state_of(restaurant, now=None):
    sub = subscription_of(restaurant)
    return {"subscription": sub, "operational": is_operational(sub, now)}


def block_reason(sub):
    if sub.status == SubStatus.TRIALING or (sub.status == SubStatus.EXPIRED and sub.trial_ends_at and not sub.last_paid_at):
        return "trial_expired"
    return {"suspended": "suspended", "cancelled": "cancelled"}.get(sub.status, "payment_overdue")


# ---- status changes ---------------------------------------------------------------------------------------------------
def record(restaurant, event, *, sub=None, from_status="", to_status="", from_plan="", to_plan="", actor=None, note=""):
    return SubscriptionHistory.objects.create(restaurant=restaurant, event=event, from_status=from_status, to_status=to_status, from_plan=from_plan,
                                              to_plan=to_plan, actor=actor if getattr(actor, "pk", None) else None, note=note[:300])


def transition(sub, to, *, event, actor=None, note="", request=None):
    """Move to a new status if the rules allow it (a no-op when already there). Returns True when something changed."""
    if sub.status == to and to != SubStatus.ACTIVE:
        return False
    if to not in TRANSITIONS[SubStatus(sub.status)]:
        raise SubscriptionBlocked("invalid_status_change", f"A subscription cannot go from {sub.status} to {to}.")
    before = sub.status
    sub.status, sub.status_reason = to, note[:200]
    sub.save(update_fields=["status", "status_reason", "updated_at"])
    record(sub.restaurant, event, from_status=before, to_status=to, actor=actor, note=note)
    audit(f"subscription.{event}", actor=actor, restaurant=sub.restaurant, obj=sub, metadata={"from": before, "to": to, "note": note[:200]}, request=request)
    return before != to


def default_plan():
    from apps.tenants.models import SubscriptionPlan

    return SubscriptionPlan.objects.filter(is_active=True).order_by("sort_order", "price").first()


def start_trial(restaurant):
    """Called once when a restaurant is registered. The trial dates are written here and nowhere else, so a trial cannot be restarted."""
    if TenantSubscription.objects.filter(restaurant=restaurant).exists():
        return None
    plan = restaurant.plan or default_plan()
    days = settings.TRIAL_DAYS if plan is None else plan.trial_days
    now = timezone.now()
    sub = TenantSubscription(restaurant=restaurant, plan=plan)
    if days > 0:
        sub.status, sub.trial_started_at, sub.trial_ends_at = SubStatus.TRIALING, now, now + timedelta(days=days)
    else:  # the plan has no trial: it must be paid for before it can be used
        sub.status, sub.status_reason = SubStatus.EXPIRED, "This plan has no free trial."
    sub.save()
    record(restaurant, "trial_started" if days > 0 else "created", to_status=sub.status, to_plan=plan.name if plan else "", note=f"{days}-day trial" if days > 0 else "No trial")
    return sub


# ---- invoices -------------------------------------------------------------------------------------------------------
def _invoice(sub, kind, plan, interval, amount, due, period_start=None, period_end_=None, note=""):
    number = next_document_number(sub.restaurant, "sub_invoice", "SUB")
    return SubscriptionInvoice.objects.create(restaurant=sub.restaurant, subscription=sub, number=number, kind=kind, plan=plan, interval=interval,
                                              period_start=period_start, period_end=period_end_, amount=money(amount), due_date=due, note=note)


def _void_open(sub, kinds):
    SubscriptionInvoice.objects.filter(subscription=sub, status="open", kind__in=kinds).update(status="void")


@transaction.atomic
def renewal_invoice(sub, now=None):
    """The invoice for the period after the current one. Safe to call again: a period is billed once."""
    now = now or timezone.now()
    sub = TenantSubscription.objects.select_for_update(of=("self",)).select_related("plan", "pending_plan").get(pk=sub.pk)
    plan = sub.pending_plan or sub.plan
    if plan is None or sub.current_period_end is None:
        return None
    price = price_for(plan, sub.interval)
    if sub.pending_plan_id is None and sub.agreed_price is not None and sub.agreed_interval == sub.interval:
        price = sub.agreed_price  # a later change of the plan's price does not change what this restaurant agreed to
    if price is None:  # the plan no longer offers this interval: carry on with its own
        price = money(plan.price)
    existing = SubscriptionInvoice.objects.filter(subscription=sub, kind="renewal", period_start=sub.current_period_end).exclude(status="void").first()
    if existing:
        return existing
    start = sub.current_period_end
    inv = _invoice(sub, "renewal", plan, plan.interval if price_for(plan, sub.interval) is None else sub.interval, price, start, start, period_end(start, sub.interval),
                   note=f"{plan.name}, {sub.interval}ly renewal")
    record(sub.restaurant, "invoice_issued", note=inv.number)
    return inv


@transaction.atomic
def plan_change(sub, plan, interval, actor=None, request=None):
    """Ask for another plan. Returns (what_happened, invoice_or_None): "invoice" (pay it to switch), "scheduled" (a downgrade at renewal) or "applied"."""
    sub = TenantSubscription.objects.select_for_update(of=("self",)).select_related("plan", "pending_plan").get(pk=sub.pk)
    price = price_for(plan, interval)
    if not plan.is_active or price is None:
        raise SubscriptionBlocked("plan_unavailable", "This plan is not available with that billing interval.")
    now = timezone.now()
    running = sub.status == SubStatus.ACTIVE and sub.current_period_end and sub.current_period_end > now and sub.plan_id
    if running and plan.pk == sub.plan_id and interval == sub.interval:
        raise SubscriptionBlocked("same_plan", "You are already on this plan.")
    current = price_for(sub.plan, sub.interval) if running else None
    if running and (price < current or (price == current and plan.pk != sub.plan_id) or interval != sub.interval):
        _check_fits(sub.restaurant, plan)  # never lose branches or users because of a downgrade
        sub.pending_plan = plan
        sub.save(update_fields=["pending_plan", "updated_at"])
        record(sub.restaurant, "downgrade_scheduled", from_plan=sub.plan.name, to_plan=plan.name, actor=actor, note=f"from {sub.current_period_end:%Y-%m-%d}")
        audit("subscription.downgrade_scheduled", actor=actor, restaurant=sub.restaurant, obj=sub, metadata={"plan": plan.slug}, request=request)
        return "scheduled", None
    _void_open(sub, ("initial", "upgrade"))
    if running:  # an upgrade inside a paid period: pay the difference for the time that is left
        total = (sub.current_period_end - sub.current_period_start).total_seconds() or 1
        share = Decimal(str(max(0.0, (sub.current_period_end - now).total_seconds()) / total))
        amount, kind = money((price - current) * share), "upgrade"
        sub.interval = interval
        note = f"Upgrade to {plan.name}: the difference for the rest of the period"
    else:  # trial, expired, overdue or cancelled: the first period of the chosen plan
        amount, kind, note = price, "initial", f"{plan.name}, first {interval}"
    inv = _invoice(sub, kind, plan, interval, amount, now + timedelta(days=3), note=note)
    record(sub.restaurant, "invoice_issued", to_plan=plan.name, actor=actor, note=inv.number)
    if inv.amount <= 0:  # nothing to pay (a free plan): switch straight away
        _apply_paid(sub, inv, None)
        return "applied", inv
    return "invoice", inv


def _check_fits(restaurant, plan):
    used, lim = usage_of(restaurant), limits_of(plan)
    over = {k: {"limit": lim[k], "used": used[k]} for k in lim if lim[k] is not None and used[k] > lim[k]}
    if over:
        raise SubscriptionBlocked("downgrade_not_possible", f"The {plan.name} plan allows fewer branches or users than you have now. Reduce them first.",
                                  over=over, plan=plan.name)


# ---- paying ---------------------------------------------------------------------------------------------------------
def _provider():
    from apps.payments.providers import get_provider

    return get_provider()


def pay_invoice(invoice, user, phone=""):
    """Start (or resume) the payment of an invoice with the platform's payment account. Nothing is paid until the provider confirms it."""
    from apps.payments.providers import ProviderError

    with transaction.atomic():
        invoice = SubscriptionInvoice.objects.select_for_update(of=("self",)).select_related("restaurant").get(pk=invoice.pk)
        if invoice.status != "open":
            raise SubscriptionBlocked("invoice_not_open", "This invoice cannot be paid.")
        waiting = invoice.payments.filter(status="pending", created_at__gte=timezone.now() - timedelta(minutes=25)).exclude(provider_ref="").first()
        if waiting:
            return waiting
        provider = _provider()
        payment = SubscriptionPayment.objects.create(
            restaurant=invoice.restaurant, invoice=invoice, reference=f"SUB{invoice.pk}-{secrets.token_hex(5)}".upper(), provider=provider.name,
            amount=invoice.amount, currency=invoice.currency, initiated_by=user)
    base = invoice.restaurant.public_url + "/manage/billing"
    try:
        created = provider.create_payment(reference=payment.reference, amount=payment.amount, currency=payment.currency, phone=phone,
                                          return_url=f"{base}?payment={payment.pk}", cancel_url=base)
    except ProviderError as exc:
        log.error("subscription payment could not start (%s): %s", payment.reference, exc)
        payment.status, payment.failure_reason = SubscriptionPayment.Status.FAILED, "The payment service could not start this payment."
        payment.save()
        raise SubscriptionBlocked("payment_service_unavailable", "The payment service is not available right now. Please try again shortly.")
    payment.provider_ref, payment.redirect_url, payment.ussd_code = created.provider_ref, created.redirect_url, created.ussd_code
    payment.save()
    audit("subscription.payment_started", actor=user, restaurant=invoice.restaurant, obj=payment, metadata={"invoice": invoice.number, "amount": str(payment.amount)})
    return payment


def settle_payment(payment_id, *, source="poll"):
    """Ask the provider what really happened to a payment and record it. Idempotent: a final payment is left alone."""
    from apps.payments.providers import ProviderError

    with transaction.atomic():
        payment = SubscriptionPayment.objects.select_for_update(of=("self",)).select_related("invoice", "restaurant").get(pk=payment_id)
        if payment.status != SubscriptionPayment.Status.PENDING or not payment.provider_ref:
            return payment
        try:
            remote = _provider().fetch_status(payment.provider_ref)
        except ProviderError as exc:
            log.warning("could not read subscription payment %s: %s", payment.reference, exc)
            return payment
        if remote.status == "pending":
            return payment
        if remote.status == "failed":
            payment.status, payment.failure_reason = SubscriptionPayment.Status.FAILED, "The payment was cancelled or expired."
            payment.save()
            from . import notices

            notices.payment_failed(payment)
            return payment
        if remote.amount != payment.amount or remote.currency.upper() != payment.currency.upper():
            payment.status, payment.failure_reason = SubscriptionPayment.Status.FAILED, "The amount paid did not match the invoice and needs a manual check."
            payment.save()
            audit("subscription.payment_mismatch", restaurant=payment.restaurant, obj=payment, metadata={"expected": str(payment.amount), "paid": str(remote.amount), "source": source})
            return payment
        payment.status, payment.confirmed_at = SubscriptionPayment.Status.SUCCEEDED, timezone.now()
        payment.save()
        sub = TenantSubscription.objects.select_for_update(of=("self",)).select_related("plan", "pending_plan").get(restaurant=payment.restaurant)
        _apply_paid(sub, payment.invoice, payment)
        audit("subscription.payment_confirmed", restaurant=payment.restaurant, obj=payment, metadata={"invoice": payment.invoice.number, "source": source})
    from . import notices

    notices.payment_confirmed(payment)
    return payment


def _apply_paid(sub, invoice, payment):
    """A confirmed payment: close the invoice, give the plan, run the period, and reopen the restaurant if it was blocked."""
    now = timezone.now()
    invoice = SubscriptionInvoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status == "paid":
        return
    invoice.status, invoice.paid_at = "paid", now
    invoice.save(update_fields=["status", "paid_at"])
    before_plan = sub.plan.name if sub.plan_id else ""
    plan, interval = invoice.plan, invoice.interval
    if invoice.kind == "upgrade":
        sub.plan, sub.interval = plan, interval
        event = "plan_upgraded"
    else:
        ongoing = sub.status == SubStatus.ACTIVE and sub.current_period_end and sub.current_period_end > now
        start = invoice.period_start if (invoice.kind == "renewal" and ongoing) else now
        if sub.pending_plan_id and invoice.kind == "renewal" and sub.pending_plan_id == plan.pk:
            try:
                _check_fits(sub.restaurant, plan)
            except SubscriptionBlocked:
                plan = sub.plan  # still too many branches or users: the renewal keeps the current plan
        sub.plan, sub.interval = plan, interval
        sub.current_period_start, sub.current_period_end = start, period_end(start, interval)
        sub.pending_plan = None
        event = "payment_confirmed" if before_plan == plan.name else "plan_changed"
    sub.agreed_price = invoice.amount if invoice.kind != "upgrade" else price_for(plan, interval)
    sub.agreed_interval = interval
    sub.last_paid_at = now
    sub.save()
    if sub.status != SubStatus.ACTIVE:
        transition(sub, SubStatus.ACTIVE, event="reactivated", note=f"Payment of {invoice.number} confirmed")
    record(sub.restaurant, event, from_plan=before_plan, to_plan=sub.plan.name, note=invoice.number)
    from apps.tenants.models import Restaurant

    Restaurant.unscoped_objects.filter(pk=sub.restaurant_id).update(plan=sub.plan)


# ---- the billing cycle ----------------------------------------------------------------------------------------------
def run_cycle(now=None):
    """Everything that must happen because time passed. Safe to run as often as you like (every few minutes is right)."""
    from . import notices

    now = now or timezone.now()
    from . import plans

    done = {"trials_expired": 0, "invoices": 0, "past_due": 0, "reminders": 0, "payments_checked": 0, "price_changes": plans.apply_due_changes(now)}
    live = TenantSubscription.objects.select_related("restaurant", "plan", "pending_plan")

    for sub in live.filter(status=SubStatus.TRIALING, trial_ends_at__lte=now):
        with transaction.atomic():
            sub = TenantSubscription.objects.select_for_update().get(pk=sub.pk)
            if sub.status == SubStatus.TRIALING and transition(sub, SubStatus.EXPIRED, event="trial_expired", note="The free trial ended without a payment."):
                done["trials_expired"] += 1
                notices.trial_expired(sub)
    for sub in live.filter(status=SubStatus.TRIALING, trial_ends_at__gt=now, trial_ends_at__lte=now + timedelta(days=3)):
        done["reminders"] += notices.trial_ending(sub)

    soon = now + timedelta(days=settings.BILLING_INVOICE_DAYS_BEFORE)
    for sub in live.filter(status=SubStatus.ACTIVE, billing_exempt=False, current_period_end__lte=soon, plan__isnull=False):
        inv = renewal_invoice(sub, now)
        if inv and inv.status == "open":
            if inv.plan.price == 0 or inv.amount == 0:  # a free plan renews itself
                with transaction.atomic():
                    _apply_paid(TenantSubscription.objects.select_for_update().get(pk=sub.pk), inv, None)
                continue
            done["invoices"] += notices.invoice_issued(inv)

    grace = timedelta(days=settings.BILLING_GRACE_DAYS)
    for sub in live.filter(status=SubStatus.ACTIVE, billing_exempt=False, current_period_end__lte=now - grace):
        with transaction.atomic():
            sub = TenantSubscription.objects.select_for_update().get(pk=sub.pk)
            if sub.status == SubStatus.ACTIVE and transition(sub, SubStatus.PAST_DUE, event="payment_overdue", note="The subscription payment was not received by the due date."):
                done["past_due"] += 1
                notices.suspended(sub)

    cutoff = now - timedelta(minutes=2)
    for pid in SubscriptionPayment.objects.filter(status="pending", created_at__lte=cutoff, created_at__gte=now - timedelta(days=2)).exclude(provider_ref="").values_list("pk", flat=True):
        settle_payment(pid, source="reconcile")
        done["payments_checked"] += 1
    return done
