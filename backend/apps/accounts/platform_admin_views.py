"""The platform team: who is an administrator and with which role. Super administrators only (permission ``admins.manage``)."""
from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.models import audit

from . import platform_perms as pp
from . import services
from .models import User
from .permissions import IsPlatformAdminOnPlatformHost


def admin_json(u):
    return {"id": u.pk, "email": u.email, "full_name": u.full_name, "role": u.platform_role, "role_label": pp.LABELS.get(u.platform_role, u.platform_role),
            "is_active": u.is_active, "mfa_enabled": u.mfa_enabled, "last_login": u.last_login}


class AdminInput(serializers.Serializer):
    email = serializers.EmailField(required=False)
    full_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    platform_role = serializers.ChoiceField(choices=pp.ROLE_CHOICES, required=False)
    is_active = serializers.BooleanField(required=False)


def _last_super(user_pk):
    return not User.objects.filter(is_platform_admin=True, is_active=True, platform_role=pp.SUPER).exclude(pk=user_pk).exists()


class AdminsView(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]

    def get(self, request):
        rows = User.objects.filter(is_platform_admin=True).order_by("email")
        return Response({"success": True, "data": {"roles": [{"id": k, "label": v, "permissions": sorted(pp.ROLES[k])} for k, v in pp.LABELS.items()], "admins": [admin_json(u) for u in rows]}})

    def post(self, request):
        ser = AdminInput(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        if not d.get("email") or not d.get("platform_role"):
            raise serializers.ValidationError({"email": "Enter the email and choose a role."})
        email = d["email"].lower()
        if User.objects.filter(email=email).exists():
            raise serializers.ValidationError({"email": "This email already has an account. Use a separate email for platform administration."})
        with transaction.atomic():
            u = User.objects.create_user(email, None, full_name=d.get("full_name", ""), is_platform_admin=True, platform_role=d["platform_role"], email_verified=True, is_staff=True)
            u.set_unusable_password()
            u.must_change_password = True
            u.save()
            audit("platform_admin.created", actor=request.user, obj=u, metadata={"role": u.platform_role, "email": email}, request=request)
        services.request_password_reset(request, email)  # the new administrator sets their own password from the emailed code
        return Response({"success": True, "data": admin_json(u)}, status=201)


class AdminDetailView(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]

    def patch(self, request, pk):
        ser = AdminInput(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        with transaction.atomic():
            u = User.objects.select_for_update().filter(pk=pk, is_platform_admin=True).first()
            if u is None:
                raise NotFound()
            losing_super = u.platform_role == pp.SUPER and u.is_active and (d.get("platform_role", u.platform_role) != pp.SUPER or d.get("is_active", True) is False)
            if losing_super and (u.pk == request.user.pk or _last_super(u.pk)):
                raise serializers.ValidationError({"detail": "There must always be another active Super Administrator. Add one first."})
            if u.pk == request.user.pk and d.get("is_active") is False:
                raise serializers.ValidationError({"detail": "You cannot deactivate yourself."})
            before = {"role": u.platform_role, "active": u.is_active}
            if "platform_role" in d:
                u.platform_role = d["platform_role"]
            if "is_active" in d:
                u.is_active = d["is_active"]
            if "full_name" in d:
                u.full_name = d["full_name"]
            u.save()
            if before != {"role": u.platform_role, "active": u.is_active}:
                services.revoke_tokens(u)  # a changed role or a deactivation takes effect at once, not at the next sign-in
            audit("platform_admin.updated", actor=request.user, obj=u, metadata={"from": before, "to": {"role": u.platform_role, "active": u.is_active}}, request=request)
        return Response({"success": True, "data": admin_json(u)})
