"""Platform analytics: every figure is computed from subscriptions, invoices and confirmed payments. Nothing is estimated or invented."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsPlatformAdminOnPlatformHost
from apps.payments.models import Withdrawal
from apps.tenants.models import Restaurant

from . import plans, services
from .models import SubscriptionHistory, SubscriptionInvoice, SubscriptionPayment, SubStatus, TenantSubscription

ZERO = Decimal("0.00")


def _months(n, now):
    """The last n month starts, oldest first."""
    y, m, out = now.year, now.month, []
    for _ in range(n):
        out.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))


def _series(qs, key, agg, months):
    got = {(r["m"].year, r["m"].month): r["v"] for r in qs.annotate(m=TruncMonth(key)).values("m").annotate(v=agg)}
    return [{"month": f"{y}-{m:02d}", "value": str(got.get((y, m), 0))} for y, m in months]


def overview(now=None):
    now = now or timezone.now()
    since30 = now - timedelta(days=30)
    subs = TenantSubscription.objects.filter(restaurant__status__in=["active", "suspended"])
    by_status = {r["status"]: r["n"] for r in subs.values("status").annotate(n=Count("id"))}
    perf = plans.performance()
    ok = SubscriptionPayment.objects.filter(status="succeeded")
    months = _months(6, now)
    churned = SubscriptionHistory.objects.filter(to_status__in=["cancelled", "expired"], created_at__gte=since30).values("restaurant").distinct().count()
    live = by_status.get(SubStatus.ACTIVE, 0) + by_status.get(SubStatus.PAST_DUE, 0)
    trials_started = SubscriptionHistory.objects.filter(event="trial_started").count()
    converted = SubscriptionHistory.objects.filter(from_status="trialing", to_status="active").values("restaurant").distinct().count()
    overdue = SubscriptionInvoice.objects.filter(status="open", due_date__lt=now)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return {
        "companies": {"total": Restaurant.unscoped_objects.exclude(status="deleted").count(), "suspended": Restaurant.unscoped_objects.filter(status="suspended").count(),
                      "deleted": Restaurant.unscoped_objects.filter(status="deleted").count()},
        "subscriptions": {"trialing": by_status.get("trialing", 0), "active": by_status.get("active", 0), "past_due": by_status.get("past_due", 0),
                          "suspended": by_status.get("suspended", 0), "expired": by_status.get("expired", 0), "cancelled": by_status.get("cancelled", 0),
                          "complimentary": subs.filter(billing_exempt=True).count()},
        "recurring": {"monthly": perf["monthly_recurring_total"], "annual": str(services.money(Decimal(perf["monthly_recurring_total"]) * 12))},
        "revenue": {"last_30_days": str(ok.filter(confirmed_at__gte=since30).aggregate(t=Sum("amount"))["t"] or ZERO),
                    "this_month": str(ok.filter(confirmed_at__gte=month_start).aggregate(t=Sum("amount"))["t"] or ZERO),
                    "all_time": str(ok.aggregate(t=Sum("amount"))["t"] or ZERO),
                    "by_month": _series(ok.filter(confirmed_at__gte=_start(months[0])), "confirmed_at", Sum("amount"), months)},
        "growth": {"new_subscriptions_by_month": _series(TenantSubscription.objects.filter(created_at__gte=_start(months[0])), "created_at", Count("id"), months)},
        "health": {"churned_30_days": churned, "churn_rate_percent": round(churned * 100 / (live + churned), 1) if (live + churned) else 0,
                   "trial_conversion_percent": round(converted * 100 / trials_started, 1) if trials_started else 0,
                   "overdue_invoices": overdue.count(), "overdue_amount": str(overdue.aggregate(t=Sum("amount"))["t"] or ZERO),
                   "failed_payments_30_days": SubscriptionPayment.objects.filter(status="failed", created_at__gte=since30).count()},
        "upcoming": {"trials_ending_7_days": subs.filter(status="trialing", trial_ends_at__lte=now + timedelta(days=7), trial_ends_at__gte=now).count(),
                     "renewals_7_days": subs.filter(status="active", billing_exempt=False, current_period_end__lte=now + timedelta(days=7), current_period_end__gte=now).count()},
        "plans": perf["plans"],
        "withdrawn": str(Withdrawal.objects.filter(restaurant__isnull=True, status="completed").aggregate(t=Sum("amount"))["t"] or ZERO),
        "generated_at": now,
    }


def _start(ym):
    from datetime import datetime, timezone as tz

    return datetime(ym[0], ym[1], 1, tzinfo=tz.utc)


class AnalyticsView(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]

    def get(self, request):
        return Response({"success": True, "data": overview()})
