"""Billing API. Tenant side (restaurant administrators, still reachable while the restaurant is inactive) and platform side."""
import csv

from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers
from apps.core.phone import PhoneField
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsPlatformAdminOnPlatformHost, IsRestaurantAdminOrAbove
from apps.core.models import audit
from apps.core.pagination import StandardPagination
from apps.reports.services import safe_cell
from apps.tenants.models import Restaurant, SubscriptionPlan

from . import services
from .models import SubscriptionHistory, SubscriptionInvoice, SubscriptionPayment, SubStatus, TenantSubscription


def _plan_json(plan, interval=None):
    return {"id": plan.pk, "name": plan.name, "slug": plan.slug, "description": plan.description, "price": str(plan.price), "interval": plan.interval,
            "annual_price": str(plan.annual_price) if plan.annual_price is not None else None, "currency": plan.currency, "max_branches": plan.max_branches,
            "max_users": plan.max_users, "trial_days": plan.trial_days, "features": plan.features, "is_featured": plan.is_featured,
            "entitlements": services.entitlements_of(plan)}


def _invoice_json(i):
    return {"id": i.pk, "number": i.number, "kind": i.kind, "plan": i.plan.name, "interval": i.interval, "amount": str(i.amount), "currency": i.currency,
            "status": i.status, "due_date": i.due_date, "issued_at": i.issued_at, "paid_at": i.paid_at, "period_start": i.period_start, "period_end": i.period_end, "note": i.note}


def _payment_json(p):
    return {"id": p.pk, "reference": p.reference, "invoice": p.invoice.number, "plan": p.invoice.plan.name, "amount": str(p.amount), "currency": p.currency,
            "status": p.status, "provider": p.provider, "provider_ref": p.provider_ref, "created_at": p.created_at, "confirmed_at": p.confirmed_at,
            "failure_reason": p.failure_reason, "redirect_url": p.redirect_url, "ussd_code": p.ussd_code, "interval": p.invoice.interval, "kind": p.invoice.kind}


def _warnings(usage, limits):
    out = []
    for kind, label in (("branches", "branch"), ("users", "user")):
        limit = limits[kind]
        if limit:
            share = usage[kind] * 100 // limit
            if usage[kind] >= limit:
                out.append(f"Your company has reached its {label} limit ({usage[kind]} of {limit}). Upgrade your plan to add more.")
            elif share >= 90:
                out.append(f"Your company has used {share}% of its available {label} capacity.")
    return out


def overview(restaurant):
    sub = services.subscription_of(restaurant)
    plan = sub.plan if sub else restaurant.plan
    usage, limits = services.usage_of(restaurant), services.limits_of(plan)
    operational = services.is_operational(sub)
    due = SubscriptionInvoice.objects.filter(restaurant=restaurant, status="open").select_related("plan").order_by("due_date")
    return {
        "status": sub.status if sub else None, "operational": operational, "reason": None if operational or sub is None else services.block_reason(sub),
        "billing_exempt": bool(sub and sub.billing_exempt), "interval": sub.interval if sub else None,
        "trial_ends_at": sub.trial_ends_at if sub else None, "period_start": sub.current_period_start if sub else None,
        "next_billing_date": sub.current_period_end if sub and sub.status == SubStatus.ACTIVE and not sub.billing_exempt else None,
        "last_paid_at": sub.last_paid_at if sub else None, "plan": _plan_json(plan) if plan else None,
        "pending_plan": _plan_json(sub.pending_plan) if sub and sub.pending_plan else None,
        "usage": usage, "limits": limits, "warnings": _warnings(usage, limits), "entitlements": services.entitlements_of(plan),
        "open_invoices": [_invoice_json(i) for i in due],
        "plans": [_plan_json(p) for p in SubscriptionPlan.objects.filter(is_active=True)],
        "history": [{"event": h.event, "from_plan": h.from_plan, "to_plan": h.to_plan, "note": h.note, "created_at": h.created_at}
                    for h in SubscriptionHistory.objects.filter(restaurant=restaurant).order_by("-created_at")[:20]],
    }


class Tenant(APIView):
    permission_classes = [IsRestaurantAdminOrAbove]


class SubscriptionView(Tenant):
    def get(self, request):
        return Response(overview(request.tenant))


class InvoicesView(Tenant):
    def get(self, request):
        return Response([_invoice_json(i) for i in SubscriptionInvoice.objects.filter(restaurant=request.tenant).select_related("plan")[:100]])


class PaymentsView(Tenant):
    def get(self, request):
        return Response([_payment_json(p) for p in SubscriptionPayment.objects.filter(restaurant=request.tenant).select_related("invoice__plan")[:100]])


class PaymentView(Tenant):
    """Opening a payment asks the payment provider what happened, so the screen can follow it until it is confirmed."""

    def get(self, request, pk):
        p = SubscriptionPayment.objects.filter(pk=pk, restaurant=request.tenant).first()
        if p is None:
            raise NotFound()
        p = services.settle_payment(p.pk, source="poll")
        return Response({**_payment_json(SubscriptionPayment.objects.select_related("invoice__plan").get(pk=p.pk)), "operational": services.state_of(request.tenant)["operational"]})


class PayInput(serializers.Serializer):
    invoice_id = serializers.IntegerField()
    phone = PhoneField(required=False, allow_blank=True, default="")


class PayView(Tenant):
    def post(self, request):
        s = PayInput(data=request.data)
        s.is_valid(raise_exception=True)
        invoice = SubscriptionInvoice.objects.filter(pk=s.validated_data["invoice_id"], restaurant=request.tenant).select_related("plan").first()
        if invoice is None:
            raise NotFound()
        payment = services.pay_invoice(invoice, request.user, s.validated_data["phone"])
        return Response(_payment_json(SubscriptionPayment.objects.select_related("invoice__plan").get(pk=payment.pk)), status=201)


class ChangeInput(serializers.Serializer):
    plan_id = serializers.IntegerField()
    interval = serializers.ChoiceField(choices=["month", "year"], default="month")


class ChangePlanView(Tenant):
    def post(self, request):
        s = ChangeInput(data=request.data)
        s.is_valid(raise_exception=True)
        plan = SubscriptionPlan.objects.filter(pk=s.validated_data["plan_id"]).first()
        sub = services.subscription_of(request.tenant)
        if plan is None or sub is None:
            raise NotFound()
        result, invoice = services.plan_change(sub, plan, s.validated_data["interval"], actor=request.user, request=request)
        return Response({"result": result, "invoice": _invoice_json(invoice) if invoice else None, **overview(request.tenant)})


class CancelDowngradeView(Tenant):
    def post(self, request):
        sub = services.subscription_of(request.tenant)
        if sub and sub.pending_plan_id:
            sub.pending_plan = None
            sub.save(update_fields=["pending_plan", "updated_at"])
            services.record(request.tenant, "downgrade_cancelled", actor=request.user)
        return Response(overview(request.tenant))


class FeaturesView(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]

    def get(self, request):
        return Response([{"code": c, "label": l} for c, l in services.FEATURES.items()])


# ---- platform ---------------------------------------------------------------------------------------------------
def _sub_row(sub):
    r = sub.restaurant
    usage = services.usage_of(r)
    plan = sub.plan
    return {"restaurant_id": r.pk, "restaurant": r.name, "slug": r.slug, "plan": plan.name if plan else None, "status": sub.status, "interval": sub.interval,
            "operational": services.is_operational(sub), "billing_exempt": sub.billing_exempt, "trial_ends_at": sub.trial_ends_at,
            "period_end": sub.current_period_end, "last_paid_at": sub.last_paid_at, "branches": usage["branches"], "users": usage["users"],
            "max_branches": plan.max_branches if plan else None, "max_users": plan.max_users if plan else None, "status_reason": sub.status_reason,
            "open_invoices": SubscriptionInvoice.objects.filter(subscription=sub, status="open").count()}


class PlatformSubscriptions(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]
    pagination_class = StandardPagination

    def get(self, request):
        qs = TenantSubscription.objects.select_related("restaurant", "plan").order_by("restaurant__name")
        p = request.query_params
        if p.get("status") in SubStatus.values:
            qs = qs.filter(status=p["status"])
        if p.get("plan", "").isdigit():
            qs = qs.filter(plan_id=int(p["plan"]))
        if q := p.get("q", "").strip()[:100]:
            qs = qs.filter(Q(restaurant__name__icontains=q) | Q(restaurant__slug__icontains=q))
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request)
        return paginator.get_paginated_response([_sub_row(s) for s in page])


class ActionInput(serializers.Serializer):
    action = serializers.ChoiceField(choices=["suspend", "activate", "extend_trial", "set_exempt", "set_plan"])
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    days = serializers.IntegerField(min_value=1, max_value=90, required=False)
    exempt = serializers.BooleanField(required=False)
    plan_id = serializers.IntegerField(required=False)


class PlatformSubscriptionAction(APIView):
    """Manual decisions of the platform owner. Each is audited with its reason; none of them takes payment or touches business data."""

    permission_classes = [IsPlatformAdminOnPlatformHost]

    def post(self, request, restaurant_id):
        from datetime import timedelta

        s = ActionInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        restaurant = Restaurant.unscoped_objects.filter(pk=restaurant_id).first()
        sub = services.subscription_of(restaurant) if restaurant else None
        if sub is None:
            raise NotFound()
        if d["action"] in ("suspend", "set_exempt", "set_plan", "extend_trial") and not d["reason"].strip():
            raise ValidationError({"reason": "Give a reason."})
        if d["action"] == "suspend":
            services.transition(sub, SubStatus.SUSPENDED, event="suspended_by_platform", actor=request.user, note=d["reason"], request=request)
        elif d["action"] == "activate":
            if sub.billing_exempt or (sub.current_period_end and sub.current_period_end > timezone.now()):
                services.transition(sub, SubStatus.ACTIVE, event="reactivated_by_platform", actor=request.user, note=d["reason"] or "Reactivated", request=request)
            elif sub.trial_ends_at and sub.trial_ends_at > timezone.now() and not sub.last_paid_at:  # suspended during the trial: back to the trial
                services.transition(sub, SubStatus.TRIALING, event="reactivated_by_platform", actor=request.user, note=d["reason"] or "Reactivated", request=request)
            else:
                raise ValidationError({"detail": "There is no paid period to reactivate. The restaurant must pay, or you can make it complimentary."})
        elif d["action"] == "extend_trial":
            if sub.last_paid_at:
                raise ValidationError({"detail": "Only a restaurant that never paid has a trial."})
            base = max(sub.trial_ends_at or timezone.now(), timezone.now())
            sub.trial_ends_at = base + timedelta(days=d.get("days", 7))
            if sub.status == SubStatus.EXPIRED:
                sub.status = SubStatus.TRIALING
            sub.save()
            services.record(restaurant, "trial_extended", actor=request.user, note=f"{d.get('days', 7)} days: {d['reason']}")
            audit("subscription.trial_extended", actor=request.user, restaurant=restaurant, obj=sub, metadata={"days": d.get("days", 7), "reason": d["reason"]}, request=request)
        elif d["action"] == "set_exempt":
            sub.billing_exempt = bool(d.get("exempt"))
            sub.save(update_fields=["billing_exempt", "updated_at"])
            services.record(restaurant, "complimentary_on" if sub.billing_exempt else "complimentary_off", actor=request.user, note=d["reason"])
            audit("subscription.exempt_changed", actor=request.user, restaurant=restaurant, obj=sub, metadata={"exempt": sub.billing_exempt, "reason": d["reason"]}, request=request)
        else:
            plan = SubscriptionPlan.objects.filter(pk=d.get("plan_id")).first()
            if plan is None:
                raise ValidationError({"plan_id": "Choose a plan."})
            before = sub.plan.name if sub.plan_id else ""
            sub.plan = plan
            sub.save(update_fields=["plan", "updated_at"])
            Restaurant.unscoped_objects.filter(pk=restaurant.pk).update(plan=plan)
            services.record(restaurant, "plan_set_by_platform", from_plan=before, to_plan=plan.name, actor=request.user, note=d["reason"])
            audit("subscription.plan_set", actor=request.user, restaurant=restaurant, obj=sub, metadata={"plan": plan.slug, "reason": d["reason"]}, request=request)
        return Response(_sub_row(TenantSubscription.objects.select_related("restaurant", "plan").get(pk=sub.pk)))


class PlatformPayments(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]

    def _qs(self, request):
        qs = SubscriptionPayment.objects.select_related("restaurant", "invoice__plan")
        p = request.query_params
        if p.get("status") in SubscriptionPayment.Status.values:
            qs = qs.filter(status=p["status"])
        if p.get("plan", "").isdigit():
            qs = qs.filter(invoice__plan_id=int(p["plan"]))
        if p.get("restaurant", "").isdigit():
            qs = qs.filter(restaurant_id=int(p["restaurant"]))
        if p.get("interval") in ("month", "year"):
            qs = qs.filter(invoice__interval=p["interval"])
        if p.get("kind") in ("initial", "renewal", "upgrade"):
            qs = qs.filter(invoice__kind=p["kind"])
        if p.get("from"):
            qs = qs.filter(created_at__date__gte=p["from"])
        if p.get("to"):
            qs = qs.filter(created_at__date__lte=p["to"])
        if q := p.get("q", "").strip()[:100]:
            qs = qs.filter(Q(reference__icontains=q) | Q(provider_ref__icontains=q) | Q(restaurant__name__icontains=q) | Q(invoice__number__icontains=q))
        return qs.order_by("-created_at")

    def _row(self, p):
        return {**_payment_json(p), "restaurant": p.restaurant.name, "restaurant_id": p.restaurant_id, "slug": p.restaurant.slug}

    def get(self, request):
        qs = self._qs(request)
        if request.query_params.get("export") == "csv":
            resp = HttpResponse(content_type="text/csv; charset=utf-8")
            resp["Content-Disposition"] = 'attachment; filename="subscription-payments.csv"'
            w = csv.writer(resp)
            w.writerow(["reference", "restaurant", "plan", "type", "interval", "amount", "currency", "status", "provider", "provider_reference", "invoice", "created", "confirmed"])
            for p in qs[:20000]:
                w.writerow([safe_cell(c) for c in [p.reference, p.restaurant.name, p.invoice.plan.name, p.invoice.kind, p.invoice.interval, p.amount, p.currency, p.status,
                                                    p.provider, p.provider_ref, p.invoice.number, p.created_at, p.confirmed_at or ""]])
            audit("billing.payments_exported", actor=request.user, request=request)
            return resp
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request)
        return paginator.get_paginated_response([self._row(p) for p in page])
