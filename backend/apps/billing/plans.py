"""Plan management for the platform owner: price versions, archive, delete, migrate and performance.

Pricing policy (applied by `set_price`, shown to the administrator before they confirm):
* new subscribers always pay the price in force when they subscribe;
* a restaurant that is already paying keeps the price it agreed (`agreed_price`) until the platform explicitly moves it;
* invoices already issued, and payments, are never changed;
* moving existing subscribers to a new price needs at least BILLING_PRICE_NOTICE_DAYS of notice, and they are told before it applies.
"""
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.core.models import audit
from apps.tenants.models import Restaurant, SubscriptionPlan

from . import notices, services
from .models import PlanMigration, PlanPriceChange, SubscriptionHistory, SubscriptionInvoice, SubscriptionPayment, SubStatus, TenantSubscription

LIVE = (SubStatus.TRIALING, SubStatus.ACTIVE, SubStatus.PAST_DUE)


def status_of(plan):
    return "archived" if plan.archived_at else "active" if plan.is_active else "inactive"


def impact(plan):
    """What depends on a plan: shown before anything destructive and used to decide whether it may be deleted."""
    subs = TenantSubscription.objects.filter(Q(plan=plan) | Q(pending_plan=plan))
    by_status = {r["status"]: r["n"] for r in subs.values("status").annotate(n=Count("id"))}
    out = {"subscribers": subs.filter(status__in=LIVE).count(), "active": by_status.get("active", 0), "trialing": by_status.get("trialing", 0),
           "past_due": by_status.get("past_due", 0), "historical_subscriptions": subs.exclude(status__in=LIVE).count(),
           "invoices": SubscriptionInvoice.objects.filter(plan=plan).count(),
           "payments": SubscriptionPayment.objects.filter(invoice__plan=plan).count(),
           "price_changes": plan.price_changes.count(), "restaurants": Restaurant.unscoped_objects.filter(plan=plan).count()}
    out["can_delete"] = not (subs.exists() or out["invoices"] or out["price_changes"] or out["restaurants"])
    return out


def monthly_equivalent(sub):
    price = sub.agreed_price if sub.agreed_price is not None and sub.agreed_interval == sub.interval else services.price_for(sub.plan, sub.interval)
    if price is None:
        return Decimal("0.00")
    return services.money(price / 12) if sub.interval == "year" else services.money(price)


# ---- pricing -----------------------------------------------------------------------------------------------------
@transaction.atomic
def set_price(plan, *, price, annual_price, effective_at, apply_to_existing, reason, confirm, actor, request=None):
    """Schedule or apply a price change. Returns (change, affected_subscribers)."""
    plan = SubscriptionPlan.objects.select_for_update().get(pk=plan.pk)
    now = timezone.now()
    effective_at = effective_at or now
    price = services.money(price)
    annual = None if annual_price in (None, "") else services.money(annual_price)
    if price < 0 or (annual is not None and annual < 0):
        raise services.SubscriptionBlocked("invalid_price", "A price cannot be negative.")
    if not reason.strip():
        raise services.SubscriptionBlocked("reason_required", "Give a reason for the price change.")
    if (price, annual) == (services.money(plan.price), None if plan.annual_price is None else services.money(plan.annual_price)):
        raise services.SubscriptionBlocked("no_change", "These are already the plan's prices.")
    affected = TenantSubscription.objects.filter(plan=plan, status__in=(SubStatus.ACTIVE, SubStatus.PAST_DUE), billing_exempt=False).count()
    if affected and not confirm:
        raise services.SubscriptionBlocked("confirmation_required", f"{affected} restaurant(s) are subscribed to this plan. Confirm the change to continue.",
                                           affected=affected)
    if apply_to_existing and affected and effective_at < now + timedelta(days=settings.BILLING_PRICE_NOTICE_DAYS):
        raise services.SubscriptionBlocked("notice_required", f"Existing subscribers must be given at least {settings.BILLING_PRICE_NOTICE_DAYS} days' notice.",
                                           notice_days=settings.BILLING_PRICE_NOTICE_DAYS)
    change = PlanPriceChange.objects.create(plan=plan, old_price=plan.price, new_price=price, old_annual_price=plan.annual_price, new_annual_price=annual,
                                            currency=plan.currency, interval=plan.interval, effective_at=effective_at, apply_to_existing=bool(apply_to_existing),
                                            reason=reason.strip()[:300], changed_by=actor)
    audit("plan.price_changed", actor=actor, obj=plan, metadata={"old": str(plan.price), "new": str(price), "annual": str(annual), "effective": effective_at.isoformat(),
                                                                "existing": bool(apply_to_existing), "reason": reason[:200]}, request=request)
    if apply_to_existing and affected:
        for sub in TenantSubscription.objects.filter(plan=plan, status__in=(SubStatus.ACTIVE, SubStatus.PAST_DUE), billing_exempt=False).select_related("restaurant"):
            notices.price_change(sub, plan, change)
    if effective_at <= now:
        apply_change(change)
    return change, affected


@transaction.atomic
def apply_change(change):
    """Put a price change into force. Subscribers who were not moved keep their agreed price."""
    change = PlanPriceChange.objects.select_for_update(of=("self",)).select_related("plan").get(pk=change.pk)
    if change.applied_at or change.cancelled_at:
        return change
    plan = SubscriptionPlan.objects.select_for_update().get(pk=change.plan_id)
    subs = TenantSubscription.objects.select_for_update().filter(plan=plan, status__in=(SubStatus.ACTIVE, SubStatus.PAST_DUE), billing_exempt=False)
    for sub in subs:
        if change.apply_to_existing:
            sub.agreed_price, sub.agreed_interval = None, ""  # the next renewal is billed at the new price
        elif sub.agreed_price is None or sub.agreed_interval != sub.interval:
            sub.agreed_price, sub.agreed_interval = services.price_for(plan, sub.interval), sub.interval  # freeze today's price for them
        sub.save(update_fields=["agreed_price", "agreed_interval", "updated_at"])
    plan.price, plan.annual_price = change.new_price, change.new_annual_price
    plan.save(update_fields=["price", "annual_price", "updated_at"])
    change.applied_at = timezone.now()
    change.save(update_fields=["applied_at"])
    return change


def apply_due_changes(now=None):
    done = 0
    for change in PlanPriceChange.objects.filter(applied_at__isnull=True, cancelled_at__isnull=True, effective_at__lte=now or timezone.now()):
        apply_change(change)
        done += 1
    return done


@transaction.atomic
def cancel_change(change, actor, request=None):
    change = PlanPriceChange.objects.select_for_update().get(pk=change.pk)
    if change.applied_at or change.cancelled_at:
        raise services.SubscriptionBlocked("not_pending", "This price change can no longer be cancelled.")
    change.cancelled_at = timezone.now()
    change.save(update_fields=["cancelled_at"])
    audit("plan.price_change_cancelled", actor=actor, obj=change.plan, metadata={"change": change.pk}, request=request)
    return change


# ---- status, deletion -----------------------------------------------------------------------------------------------
def set_active(plan, active, actor, request=None):
    if active and plan.archived_at:
        raise services.SubscriptionBlocked("plan_archived", "Restore the plan before activating it.")
    plan.is_active = active
    plan.save(update_fields=["is_active", "updated_at"])
    audit("plan.activated" if active else "plan.deactivated", actor=actor, obj=plan, request=request)


def archive(plan, actor, request=None):
    from django.utils import timezone as tz

    plan.archived_at, plan.is_active = tz.now(), False
    plan.save(update_fields=["archived_at", "is_active", "updated_at"])
    audit("plan.archived", actor=actor, obj=plan, metadata=impact(plan), request=request)


def restore(plan, actor, request=None):
    if not plan.archived_at:
        raise services.SubscriptionBlocked("not_archived", "This plan is not archived.")
    plan.archived_at = None  # comes back inactive: the administrator activates it deliberately
    plan.save(update_fields=["archived_at", "updated_at"])
    audit("plan.restored", actor=actor, obj=plan, request=request)


@transaction.atomic
def delete_plan(plan, confirm, actor, request=None):
    plan = SubscriptionPlan.objects.select_for_update().get(pk=plan.pk)
    info = impact(plan)
    if confirm != plan.slug:
        raise services.SubscriptionBlocked("confirmation_required", "Type the plan code to confirm the deletion.", impact=info)
    if not info["can_delete"]:
        raise services.SubscriptionBlocked("plan_in_use", "This plan has subscribers, invoices or price history, so it cannot be deleted. Archive it instead: new "
                                           "subscriptions stop and every record is kept.", impact=info, alternative="archive")
    audit("plan.deleted", actor=actor, metadata={"slug": plan.slug, "name": plan.name}, request=request)
    plan.delete()


# ---- migration -------------------------------------------------------------------------------------------------------
def _features(plan):
    return sorted(c for c, on in services.entitlements_of(plan).items() if on)


def preview_migration(old, new, mode):
    rows, movable = [], 0
    diff = {"added": sorted(set(_features(new)) - set(_features(old))), "removed": sorted(set(_features(old)) - set(_features(new)))}
    for sub in TenantSubscription.objects.filter(plan=old, status__in=LIVE).select_related("restaurant"):
        problem = ""
        if services.price_for(new, sub.interval) is None:
            problem = f"The {new.name} plan is not offered {sub.interval}ly."
        else:
            try:
                services._check_fits(sub.restaurant, new)
            except services.SubscriptionBlocked as exc:
                problem = str(exc.detail)
        movable += not problem
        rows.append({"restaurant_id": sub.restaurant_id, "restaurant": sub.restaurant.name, "status": sub.status, "interval": sub.interval,
                     "old_price": str(sub.agreed_price if sub.agreed_price is not None and sub.agreed_interval == sub.interval else services.price_for(old, sub.interval) or ""),
                     "new_price": str(services.price_for(new, sub.interval) or ""), "usage": services.usage_of(sub.restaurant), "can_move": not problem, "problem": problem})
    return {"from": old.name, "to": new.name, "mode": mode, "movable": movable, "blocked": len(rows) - movable, "subscribers": rows,
            "limits": {"old": services.limits_of(old), "new": services.limits_of(new)}, "features": diff}


@transaction.atomic
def migrate(old, new, mode, reason, actor, request=None):
    if old.pk == new.pk:
        raise services.SubscriptionBlocked("same_plan", "Choose a different plan to move subscribers to.")
    if not new.is_active or new.archived_at:
        raise services.SubscriptionBlocked("plan_unavailable", "The replacement plan must be active.")
    if not reason.strip():
        raise services.SubscriptionBlocked("reason_required", "Give a reason for the migration.")
    plan = preview_migration(old, new, mode)
    moved, skipped = 0, []
    for row in plan["subscribers"]:
        if not row["can_move"]:
            skipped.append({"restaurant": row["restaurant"], "reason": row["problem"]})
            continue
        sub = TenantSubscription.objects.select_for_update(of=("self",)).select_related("restaurant").get(restaurant_id=row["restaurant_id"])
        immediate = mode == "now" or sub.status == SubStatus.TRIALING
        if immediate:
            sub.plan, sub.pending_plan, sub.agreed_price, sub.agreed_interval = new, None, None, ""
            Restaurant.unscoped_objects.filter(pk=sub.restaurant_id).update(plan=new)
        else:
            sub.pending_plan = new
        sub.save()
        services.record(sub.restaurant, "plan_migrated" if immediate else "plan_migration_scheduled", from_plan=old.name, to_plan=new.name, actor=actor, note=reason[:200])
        notices.plan_migrated(sub, old, new, immediate)
        moved += 1
    record = PlanMigration.objects.create(from_plan=old, to_plan=new, mode=mode, moved=moved, skipped=skipped, reason=reason.strip()[:300], actor=actor)
    audit("plan.migrated", actor=actor, obj=old, metadata={"to": new.slug, "mode": mode, "moved": moved, "skipped": len(skipped), "reason": reason[:200]}, request=request)
    return record


# ---- performance ----------------------------------------------------------------------------------------------------
def performance():
    since = timezone.now() - timedelta(days=30)
    revenue = {r["invoice__plan"]: r["total"] for r in SubscriptionPayment.objects.filter(status="succeeded", confirmed_at__gte=since).values("invoice__plan").annotate(total=Sum("amount"))}
    upgrades = {r["to_plan"]: r["n"] for r in SubscriptionHistory.objects.filter(event="plan_upgraded").values("to_plan").annotate(n=Count("id"))}
    downgrades = {r["from_plan"]: r["n"] for r in SubscriptionHistory.objects.filter(event__in=("downgrade_scheduled", "plan_migration_scheduled")).values("from_plan").annotate(n=Count("id"))}
    plans, total_mrr = [], Decimal("0.00")
    for plan in SubscriptionPlan.objects.all():
        subs = list(TenantSubscription.objects.filter(plan=plan).select_related("plan"))
        paying = [s for s in subs if s.status == SubStatus.ACTIVE and not s.billing_exempt]
        mrr = sum((monthly_equivalent(s) for s in paying), Decimal("0.00"))
        total_mrr += mrr
        plans.append({"id": plan.pk, "name": plan.name, "slug": plan.slug, "status": status_of(plan), "subscribers": len([s for s in subs if s.status in LIVE]),
                      "active": len(paying), "trialing": len([s for s in subs if s.status == SubStatus.TRIALING]), "cancelled": len([s for s in subs if s.status == SubStatus.CANCELLED]),
                      "complimentary": len([s for s in subs if s.billing_exempt]), "monthly_recurring": str(services.money(mrr)), "annual_recurring": str(services.money(mrr * 12)),
                      "revenue_30_days": str(revenue.get(plan.pk, Decimal("0.00"))), "upgrades": upgrades.get(plan.name, 0), "downgrades": downgrades.get(plan.name, 0)})
    for p in plans:
        p["share"] = round(float(Decimal(p["monthly_recurring"]) * 100 / total_mrr), 1) if total_mrr else 0
    return {"plans": plans, "monthly_recurring_total": str(services.money(total_mrr))}
