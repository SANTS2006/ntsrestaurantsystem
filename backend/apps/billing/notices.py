"""Subscription messages, in the app and by email. Each is sent once (the email carries a deduplication key), and a failure here
never undoes a payment or a status change."""
import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Role, User, holds
from apps.notifications.inapp import notify_users
from apps.notifications.services import queue_email

log = logging.getLogger(__name__)
LINK = "/manage/billing"


def _admins(restaurant):
    return list(User.objects.filter(holds([Role.RESTAURANT_ADMIN], "memberships__"), memberships__restaurant=restaurant, memberships__is_active=True,
                                    is_active=True).distinct())


def _platform():
    return list(User.objects.filter(is_platform_admin=True, is_active=True))


def _send(restaurant, title, text, *, key, lines=(), email=True, platform=False, link=LINK):
    """Tell the restaurant's administrators (or, with platform=True, the platform's) once."""
    try:
        with transaction.atomic():
            people = _platform() if platform else _admins(restaurant)
            where = "/admin/subscriptions" if platform else link
            url = f"{settings.PUBLIC_URL_SCHEME}://{settings.PLATFORM_DOMAIN}{where}" if platform else restaurant.public_url + where
            notify_users(people, "billing", title, text, where, None if platform else restaurant)
            if email:
                for u in people:
                    queue_email("billing_notice", u.email, {"name": u.full_name, "subject": title, "heading": title, "text": text, "lines": list(lines), "url": url},
                                restaurant=restaurant, branded=False, dedupe_key=f"{key}:{u.pk}")
        return 1
    except Exception:  # noqa: BLE001
        log.exception("could not send a subscription notice")
        return 0


def _day(moment):
    return f"{moment:%d %b %Y}" if moment else ""


def registered(restaurant, sub):
    _send(restaurant, "New restaurant registered", f"{restaurant.name} joined the platform.", key=f"reg:{restaurant.pk}", platform=True, email=False)
    if sub and sub.trial_ends_at:
        _send(restaurant, "Your free trial has started", f"Your trial of {sub.plan.name if sub.plan else 'the platform'} runs until {_day(sub.trial_ends_at)}.",
              key=f"trial-start:{restaurant.pk}", email=False)  # the welcome email already carries the sign-in link


def trial_ending(sub):
    return _send(sub.restaurant, "Your free trial ends soon", f"Your trial ends on {_day(sub.trial_ends_at)}. Choose a plan and pay to keep using the system.",
                 key=f"trial-end-soon:{sub.pk}:{sub.trial_ends_at:%Y%m%d}")


def trial_expired(sub):
    _send(sub.restaurant, "Your free trial has ended", "Staff and customers can no longer sign in. Choose a plan and pay to restore access.", key=f"trial-over:{sub.pk}")
    _send(sub.restaurant, "A free trial ended", f"{sub.restaurant.name}'s trial ended without a payment.", key=f"trial-over-p:{sub.pk}", platform=True, email=False)


def invoice_issued(inv):
    return _send(inv.restaurant, "Subscription invoice", f"Invoice {inv.number}: {inv.currency} {inv.amount}, due {_day(inv.due_date)}.",
                 key=f"invoice:{inv.pk}", lines=[inv.note])


def suspended(sub):
    _send(sub.restaurant, "Subscription payment overdue", "Operational access has been suspended. Your data is safe. Pay the outstanding invoice to restore access.",
          key=f"overdue:{sub.pk}:{sub.current_period_end:%Y%m%d}")
    _send(sub.restaurant, "A restaurant was suspended", f"{sub.restaurant.name} was suspended for an overdue payment.", key=f"overdue-p:{sub.pk}:{sub.current_period_end:%Y%m%d}",
          platform=True, email=False)


def payment_confirmed(payment):
    r = payment.restaurant
    _send(r, "Payment received", f"Payment {payment.reference} of {payment.currency} {payment.amount} was confirmed. Thank you.", key=f"paid:{payment.pk}")
    _send(r, "Subscription payment received", f"{r.name} paid {payment.currency} {payment.amount} ({payment.invoice.number}).", key=f"paid-p:{payment.pk}", platform=True, email=False)


def payment_failed(payment):
    r = payment.restaurant
    _send(r, "Payment failed", f"Payment {payment.reference} was not completed: {payment.failure_reason}", key=f"failed:{payment.pk}")
    _send(r, "A subscription payment failed", f"{r.name}: payment {payment.reference} failed.", key=f"failed-p:{payment.pk}", platform=True, email=False)


def price_change(sub, plan, change):
    """Told in advance: current price, new price, when, and for which billing interval."""
    old = change.old_annual_price if sub.interval == "year" and plan.interval == "month" else change.old_price
    new = change.new_annual_price if sub.interval == "year" and plan.interval == "month" else change.new_price
    _send(sub.restaurant, "Your plan price is changing",
          f"From {_day(change.effective_at)} the {plan.name} plan ({sub.interval}ly) costs {change.currency} {new} instead of {change.currency} {old}. "
          f"Renewals invoiced after that date use the new price. Invoices already issued do not change.", key=f"price:{change.pk}:{sub.pk}",
          lines=[f"Current price: {change.currency} {old}", f"New price: {change.currency} {new}", f"Effective: {_day(change.effective_at)}", f"Reason: {change.reason}"])


def plan_migrated(sub, old, new, immediate):
    when = "now" if immediate else "from your next renewal"
    _send(sub.restaurant, "Your plan is changing", f"The {old.name} plan is being retired. Your subscription moves to the {new.name} plan {when}. Nothing is deleted.",
          key=f"migrate:{sub.pk}:{old.pk}:{new.pk}:{'now' if immediate else 'renewal'}")


def company_status(restaurant, event, history_id):
    text = {"suspended": "Your restaurant system has been suspended by the platform. Please contact platform support.",
            "activated": "Your restaurant system has been reactivated by the platform.",
            "deleted": "Your restaurant has been removed from the platform. Contact platform support if this is a mistake.",
            "restored": "Your restaurant has been restored by the platform. It stays suspended until the platform reactivates it."}[event]
    _send(restaurant, f"Restaurant {event}", text, key=f"company-{event}:{history_id}")
