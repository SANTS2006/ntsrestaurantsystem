"""Platform administrator's plan tools (prices, history, archive, migration, performance). Plan lists and edits are in tenants.platform_views."""
from decimal import Decimal, InvalidOperation

from django.utils.dateparse import parse_datetime
from rest_framework import serializers
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsPlatformAdminOnPlatformHost
from apps.tenants.models import SubscriptionPlan

from . import plans, services
from .models import PlanMigration, PlanPriceChange, TenantSubscription


def get_plan(pk):
    plan = SubscriptionPlan.objects.filter(pk=pk).first()
    if plan is None:
        raise NotFound()
    return plan


class PlanTool(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]


class ImpactView(PlanTool):
    def get(self, request, pk):
        return Response(plans.impact(get_plan(pk)))


class PriceInput(serializers.Serializer):
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"))
    annual_price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"), required=False, allow_null=True)
    effective_at = serializers.DateTimeField(required=False, allow_null=True)
    apply_to_existing = serializers.BooleanField(default=False)
    reason = serializers.CharField(max_length=300)
    confirm = serializers.BooleanField(default=False)


def change_json(c):
    return {"id": c.pk, "old_price": str(c.old_price), "new_price": str(c.new_price), "old_annual_price": None if c.old_annual_price is None else str(c.old_annual_price),
            "new_annual_price": None if c.new_annual_price is None else str(c.new_annual_price), "currency": c.currency, "interval": c.interval, "effective_at": c.effective_at,
            "apply_to_existing": c.apply_to_existing, "reason": c.reason, "changed_by": (c.changed_by.full_name or c.changed_by.email) if c.changed_by else None,
            "created_at": c.created_at, "applied_at": c.applied_at, "cancelled_at": c.cancelled_at,
            "state": "cancelled" if c.cancelled_at else "applied" if c.applied_at else "scheduled"}


class PriceView(PlanTool):
    def post(self, request, pk):
        s = PriceInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        change, affected = plans.set_price(get_plan(pk), price=d["price"], annual_price=d.get("annual_price"), effective_at=d.get("effective_at"),
                                           apply_to_existing=d["apply_to_existing"], reason=d["reason"], confirm=d["confirm"], actor=request.user, request=request)
        return Response({**change_json(PlanPriceChange.objects.select_related("changed_by").get(pk=change.pk)), "affected_subscribers": affected}, status=201)


class PricingHistoryView(PlanTool):
    def get(self, request, pk):
        return Response([change_json(c) for c in get_plan(pk).price_changes.select_related("changed_by")])


class CancelChangeView(PlanTool):
    def post(self, request, pk, change_id):
        change = PlanPriceChange.objects.filter(pk=change_id, plan_id=pk).first()
        if change is None:
            raise NotFound()
        return Response(change_json(plans.cancel_change(change, request.user, request)))


class StateView(PlanTool):
    def post(self, request, pk, act):
        plan = get_plan(pk)
        if act in ("activate", "deactivate"):
            plans.set_active(plan, act == "activate", request.user, request)
        elif act == "archive":
            plans.archive(plan, request.user, request)
        elif act == "restore":
            plans.restore(plan, request.user, request)
        else:
            raise NotFound()
        plan.refresh_from_db()
        return Response({"id": plan.pk, "status": plans.status_of(plan), "is_active": plan.is_active})


class SubscribersView(PlanTool):
    def get(self, request, pk):
        plan = get_plan(pk)
        subs = TenantSubscription.objects.filter(plan=plan).select_related("restaurant").order_by("restaurant__name")
        return Response([{"restaurant_id": s.restaurant_id, "restaurant": s.restaurant.name, "slug": s.restaurant.slug, "status": s.status, "interval": s.interval,
                          "agreed_price": None if s.agreed_price is None else str(s.agreed_price), "pending_plan": s.pending_plan.name if s.pending_plan_id else None,
                          "period_end": s.current_period_end, "complimentary": s.billing_exempt, "usage": services.usage_of(s.restaurant)} for s in subs])


class MigrateInput(serializers.Serializer):
    to_plan_id = serializers.IntegerField()
    mode = serializers.ChoiceField(choices=["at_renewal", "now"], default="at_renewal")
    preview = serializers.BooleanField(default=True)  # nothing changes unless the caller sends preview=false
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class MigrateView(PlanTool):
    def post(self, request, pk):
        s = MigrateInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        old, new = get_plan(pk), SubscriptionPlan.objects.filter(pk=d["to_plan_id"]).first()
        if new is None:
            raise ValidationError({"to_plan_id": "Choose the replacement plan."})
        if d["preview"]:
            return Response(plans.preview_migration(old, new, d["mode"]))
        record = plans.migrate(old, new, d["mode"], d["reason"], request.user, request)
        return Response({"moved": record.moved, "skipped": record.skipped, "mode": record.mode}, status=201)


class MigrationsView(PlanTool):
    def get(self, request):
        return Response([{"id": m.pk, "from": m.from_plan.name, "to": m.to_plan.name, "mode": m.mode, "moved": m.moved, "skipped": m.skipped, "reason": m.reason,
                          "by": (m.actor.full_name or m.actor.email) if m.actor else None, "created_at": m.created_at}
                         for m in PlanMigration.objects.select_related("from_plan", "to_plan", "actor")[:50]])


class PerformanceView(PlanTool):
    def get(self, request):
        return Response(plans.performance())
