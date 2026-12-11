from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts import services
from apps.accounts.models import Membership, Role
from rest_framework.exceptions import ValidationError

from apps.accounts.permissions import IsPlatformAdminOnPlatformHost
from apps.core.models import AuditLog, audit

from .models import Branch, PlatformSettings, Restaurant, RestaurantSettings, SubscriptionPlan
from .platform_serializers import (AuditLogSerializer, PlatformSettingsSerializer,
                                   PublicPlatformSettingsSerializer, RestaurantAdminSerializer,
                                   RestaurantRegistrationSerializer, SubscriptionPlanSerializer)


class PublicSettingsView(APIView):
    """Marketing-site data: platform name, WhatsApp number, support email."""

    permission_classes = [AllowAny]
    authentication_classes: list = []

    def get(self, request):
        return Response({"success": True, "data": PublicPlatformSettingsSerializer(PlatformSettings.load()).data})


class PublicPlansView(APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []

    def get(self, request):
        plans = SubscriptionPlan.objects.filter(is_active=True)
        return Response({"success": True, "data": SubscriptionPlanSerializer(plans, many=True).data})


class PlatformSettingsView(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]

    def get(self, request):
        return Response({"success": True, "data": PlatformSettingsSerializer(PlatformSettings.load()).data})

    def patch(self, request):
        obj = PlatformSettings.load()
        s = PlatformSettingsSerializer(obj, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        audit("platform.settings_updated", actor=request.user, metadata={"fields": sorted(s.validated_data)}, request=request)
        return Response({"success": True, "data": s.data})


class MfaPolicyView(APIView):
    """Turn the platform-wide two-step-verification requirement on or off. Needs the administrator's password and, if they have
    two-step verification, a current code. Turning it off also lets administrators switch their own factor off. Audited."""

    permission_classes = [IsPlatformAdminOnPlatformHost]

    def get(self, request):
        from apps.accounts import mfa

        return Response({"success": True, "data": {"enforced": mfa.enforced(), "master_switch": bool(settings.MFA_ENFORCEMENT)}})

    def post(self, request):
        from django.contrib.auth import authenticate

        from apps.accounts import mfa

        want = request.data.get("enforced")
        if not isinstance(want, bool):
            raise ValidationError({"enforced": "Send true or false."})
        if not settings.MFA_ENFORCEMENT:
            raise ValidationError({"enforced": "Two-step verification is disabled in the server configuration (MFA_ENFORCEMENT)."})
        u = request.user
        if authenticate(request, username=u.email, password=str(request.data.get("password", ""))) is None:
            audit("platform.mfa_policy_refused", actor=u, metadata={"reason": "password"}, request=request)
            raise ValidationError({"password": "Your password is not correct."})
        if mfa.challenge_required(u):
            ok, how = mfa.verify(u, str(request.data.get("code", "")))
            if not ok:
                audit("platform.mfa_policy_refused", actor=u, metadata={"reason": f"mfa:{how}"}, request=request)
                raise ValidationError({"code": "Enter a current code from your authenticator app."})
        obj = PlatformSettings.load()
        obj.mfa_enforced = want
        obj.save(update_fields=["mfa_enforced"])
        audit("platform.mfa_enforced" if want else "platform.mfa_not_enforced", actor=u, request=request)
        return Response({"success": True, "data": {"enforced": mfa.enforced(), "master_switch": True}})


class SubscriptionPlanViewSet(viewsets.ModelViewSet):
    permission_classes = [IsPlatformAdminOnPlatformHost]
    serializer_class = SubscriptionPlanSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]  # delete only removes a plan nothing depends on

    def get_queryset(self):
        qs = SubscriptionPlan.objects.all()
        if self.action == "list" and self.request.query_params.get("archived") != "1":
            qs = qs.filter(archived_at__isnull=True)
        elif self.action == "list":
            qs = qs.filter(archived_at__isnull=False)
        return qs

    def destroy(self, request, *args, **kwargs):
        from apps.billing import plans

        plans.delete_plan(self.get_object(), str(request.data.get("confirm", "")), request.user, request)
        return Response(status=204)

    def perform_create(self, serializer):
        plan = serializer.save()
        audit("plan.created", actor=self.request.user, obj=plan, request=self.request)

    def perform_update(self, serializer):
        plan = serializer.save()
        audit("plan.updated", actor=self.request.user, obj=plan, metadata={"fields": sorted(serializer.validated_data)}, request=self.request)


class PlatformRestaurantViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin,
                                mixins.CreateModelMixin, viewsets.GenericViewSet):
    """Restaurants are never deleted (financial history): suspend instead."""

    permission_classes = [IsPlatformAdminOnPlatformHost]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = Restaurant.unscoped_objects.select_related("plan").annotate(
            branches_count=Count("branches", distinct=True),
            staff_count=Count("memberships", filter=~Q(memberships__role=Role.CUSTOMER), distinct=True),
            customers_count=Count("memberships", filter=Q(memberships__role=Role.CUSTOMER), distinct=True),
        )
        p = self.request.query_params
        if q := p.get("q", "").strip():
            qs = qs.filter(Q(name__icontains=q) | Q(slug__icontains=q) | Q(contact_email__icontains=q))
        if p.get("status") in ("active", "suspended", "deleted"):
            qs = qs.filter(status=p["status"])
        elif self.action == "list":
            qs = qs.exclude(status="deleted")  # deleted companies have their own list
        return qs.order_by("name")

    def get_serializer_class(self):
        return RestaurantRegistrationSerializer if self.action == "create" else RestaurantAdminSerializer

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "request": self.request}

    def create(self, request, *args, **kwargs):
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        with transaction.atomic():  # tenant, settings, default branch, admin and onboarding email succeed or fail together
            restaurant = s.save()
            RestaurantSettings.objects.create(restaurant=restaurant, seo_title=restaurant.name[:70],
                                              seo_description=restaurant.description[:160])
            Branch.unscoped.create(restaurant=restaurant, name="Main Branch", code="MAIN", address=restaurant.address,
                                   phone=restaurant.contact_phone, email=restaurant.contact_email)
            try:
                services.onboard_restaurant_admin(request, restaurant, d["admin_email"], d["admin_full_name"])
            except services.FlowError as e:
                transaction.set_rollback(True)
                return Response({"success": False, "error": {"code": e.code, "message": e.message}}, status=e.status)
            audit("restaurant.registered", actor=request.user, restaurant=restaurant, obj=restaurant,
                  metadata={"slug": restaurant.slug}, request=request)
            from apps.billing import notices as billing_notices, services as billing

            billing_notices.registered(restaurant, billing.subscription_of(restaurant))  # the 14-day trial was started when the restaurant was created
        restaurant = self.get_queryset().get(pk=restaurant.pk)
        return Response({"success": True, "data": RestaurantAdminSerializer(restaurant, context={"request": request}).data}, status=201)

    def partial_update(self, request, *args, **kwargs):
        response = super().partial_update(request, *args, **kwargs)
        audit("restaurant.updated", actor=request.user, restaurant=self.get_object(), obj=self.get_object(),
              metadata={"fields": sorted(request.data.keys())}, request=request)
        return response

    # status -> the statuses it may come from, and whether a reason is required
    def _change(self, request, to, event, *, sources, reason_required, confirm_slug=False):
        from django.utils import timezone

        from apps.billing import notices, services as billing
        from apps.tenants.models import CompanyStatusHistory

        reason = str(request.data.get("reason", "")).strip()[:300]
        with transaction.atomic():
            restaurant = Restaurant.unscoped_objects.select_for_update().get(pk=self.get_object().pk)
            if restaurant.status not in sources:
                raise ValidationError({"detail": f"A {restaurant.status} restaurant cannot be {event}."})
            if reason_required and not reason:
                raise ValidationError({"reason": "Give a reason."})
            if confirm_slug and str(request.data.get("confirm", "")) != restaurant.slug:
                raise ValidationError({"confirm": "Type the restaurant's slug to confirm."})
            before = restaurant.status
            now = timezone.now()
            Restaurant.unscoped_objects.filter(pk=restaurant.pk).update(
                status=to, status_reason=reason if to != "active" else "", status_changed_at=now, deleted_at=now if to == "deleted" else None)
            history = CompanyStatusHistory.objects.create(restaurant=restaurant, from_status=before, to_status=to, reason=reason, actor=request.user)
            audit(f"restaurant.{event}", actor=request.user, restaurant=restaurant, obj=restaurant, metadata={"reason": reason, "from": before, "to": to}, request=request)
        notices.company_status(restaurant, event, history.pk)
        annotated = self.get_queryset().filter(pk=restaurant.pk).first() or Restaurant.unscoped_objects.get(pk=restaurant.pk)
        data = RestaurantAdminSerializer(annotated, context={"request": request}).data
        state = billing.state_of(restaurant)
        note = None
        if to == "active" and not state["operational"]:
            note = "The restaurant is active, but its subscription is not: staff and customers stay blocked until it is paid or the platform reactivates the subscription."
        return Response({"success": True, "data": {**data, "subscription_operational": state["operational"], "note": note}})

    @action(detail=True, methods=["post"])
    def suspend(self, request, pk=None):
        return self._change(request, "suspended", "suspended", sources=("active",), reason_required=True)

    @action(detail=True, methods=["post"])
    def activate(self, request, pk=None):
        return self._change(request, "active", "activated", sources=("suspended",), reason_required=False)

    @action(detail=True, methods=["post"], url_path="delete")
    def delete_company(self, request, pk=None):
        return self._change(request, "deleted", "deleted", sources=("active", "suspended"), reason_required=True, confirm_slug=True)

    @action(detail=True, methods=["post"])
    def restore(self, request, pk=None):
        return self._change(request, "suspended", "restored", sources=("deleted",), reason_required=False)

    @action(detail=True, methods=["post"])
    def purge(self, request, pk=None):
        """Remove a deleted company and everything that belongs to it, for good. Super administrators only. It is refused while the company
        is not deleted, until the retention period has passed, and for companies whose financial records the system must keep."""
        from datetime import timedelta

        from django.db.models import ProtectedError
        from django.utils import timezone

        reason = str(request.data.get("reason", "")).strip()[:300]
        with transaction.atomic():
            r = Restaurant.unscoped_objects.select_for_update().get(pk=self.get_object().pk)
            if r.status != "deleted":
                raise ValidationError({"detail": "Only a deleted company can be removed permanently. Delete it first."})
            wait = settings.COMPANY_PURGE_MIN_DAYS
            if r.deleted_at and r.deleted_at > timezone.now() - timedelta(days=wait):
                raise ValidationError({"detail": f"A deleted company is kept for {wait} days before it can be removed permanently (until {(r.deleted_at + timedelta(days=wait)).date()})."})
            if not reason:
                raise ValidationError({"reason": "Give a reason."})
            if str(request.data.get("confirm", "")) != r.slug or request.data.get("understand") is not True:
                raise ValidationError({"confirm": "Type the restaurant's slug and tick that this cannot be undone."})
            facts = {"name": r.name, "slug": r.slug, "memberships": r.memberships.count(), "reason": reason, "deleted_at": str(r.deleted_at)}
            from apps.core.models import AuditLog
            from apps.tenants.models import Branch, CompanyStatusHistory

            clearable = (Branch, CompanyStatusHistory, AuditLog)  # structure and trail rows: removed or detached; anything else is a record to keep
            try:
                with transaction.atomic():
                    for _ in range(6):
                        try:
                            r.delete()
                            break
                        except ProtectedError as exc:
                            other = [o for o in exc.protected_objects if not isinstance(o, clearable)]
                            if other:
                                raise
                            CompanyStatusHistory.objects.filter(restaurant=r).delete()
                            AuditLog.objects.filter(restaurant=r).update(restaurant=None)  # the trail stays, without the link
                            Branch.unscoped.filter(restaurant=r).delete()
                    else:
                        raise ValidationError({"detail": "The company could not be removed completely, so nothing was removed."})
            except ProtectedError as exc:
                kinds = sorted({str(o._meta.verbose_name_plural) for o in exc.protected_objects if not isinstance(o, clearable)})[:6]
                raise ValidationError({"detail": "This company has financial records that must be kept (" + ", ".join(kinds) + "), so it cannot be removed permanently. It stays deleted."})
            audit("restaurant.purged", actor=request.user, metadata=facts, request=request)
        return Response({"success": True, "data": {"purged": True}})

    @action(detail=True, methods=["get"])
    def history(self, request, pk=None):
        rows = self.get_object().status_history.select_related("actor")[:50]
        return Response({"success": True, "data": [{"from": h.from_status, "to": h.to_status, "reason": h.reason, "by": (h.actor.full_name or h.actor.email) if h.actor else None,
                                                    "at": h.created_at} for h in rows]})


class PlatformDashboardView(APIView):
    """Global counts. Order/payment/revenue figures arrive with Phases 5-6 (no placeholder numbers)."""

    permission_classes = [IsPlatformAdminOnPlatformHost]

    def get(self, request):
        r = Restaurant.unscoped_objects
        m = Membership.objects.filter(is_active=True)
        return Response({"success": True, "data": {
            "restaurants_total": r.count(),
            "restaurants_active": r.filter(status="active").count(),
            "restaurants_suspended": r.filter(status="suspended").count(),
            "branches_total": Branch.unscoped.count(),
            "customers_total": m.filter(role=Role.CUSTOMER).count(),
            "employees_total": m.exclude(role=Role.CUSTOMER).count(),
        }})


class AuditLogViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    permission_classes = [IsPlatformAdminOnPlatformHost]
    serializer_class = AuditLogSerializer

    def get_queryset(self):
        qs = AuditLog.objects.select_related("actor", "restaurant").order_by("-created_at")
        p = self.request.query_params
        if p.get("action"):
            qs = qs.filter(action__startswith=p["action"])
        if p.get("restaurant", "").isdigit():
            qs = qs.filter(restaurant_id=int(p["restaurant"]))
        if p.get("actor"):
            qs = qs.filter(actor__email__icontains=p["actor"][:120])
        for key, lookup in (("from", "created_at__date__gte"), ("to", "created_at__date__lte")):
            if p.get(key):
                try:
                    qs = qs.filter(**{lookup: __import__("datetime").date.fromisoformat(p[key])})
                except ValueError:
                    raise ValidationError({key: "Use the format YYYY-MM-DD."})
        return qs
