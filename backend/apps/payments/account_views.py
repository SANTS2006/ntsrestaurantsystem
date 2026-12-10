"""A restaurant's own Monime account (credentials, encrypted) and its withdrawals; the platform's withdrawals use the same machinery."""
import secrets

from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsPlatformAdminOnPlatformHost, IsRestaurantAdminOrAbove
from apps.core.models import audit

from . import withdrawals
from .models import PaymentAccount, Withdrawal
from .providers import Creds, MonimeProvider, ProviderError
from .vault import hint, seal, unseal


def account_json(acc, request):
    if acc is None:
        return {"configured": False, "is_active": False}
    return {"configured": True, "provider": acc.provider, "is_active": acc.is_active, "space_id": acc.space_id, "token_hint": hint(unseal(acc.access_token_enc)),
            "webhook_secret_set": bool(acc.webhook_secret_enc), "financial_account_id": acc.financial_account_id,
            "webhook_url": request.build_absolute_uri(f"/api/v1/payments/webhooks/monime/{acc.webhook_token}/"),
            "verified_at": acc.verified_at, "last_error": acc.last_error, "rotated_at": acc.rotated_at, "updated_at": acc.updated_at}


class AccountInput(serializers.Serializer):
    space_id = serializers.RegexField(r"^[A-Za-z0-9_-]{3,100}$", required=False)
    access_token = serializers.CharField(required=False, max_length=400, trim_whitespace=True)
    webhook_secret = serializers.CharField(required=False, max_length=100, min_length=32, trim_whitespace=True)
    financial_account_id = serializers.RegexField(r"^[A-Za-z0-9_-]{0,60}$", required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False)


class AccountView(APIView):
    """Administrators connect their own Monime account. Secrets are write-only: they are never sent back, logged or audited."""

    permission_classes = [IsRestaurantAdminOrAbove]

    def get(self, request):
        return Response({"success": True, "data": account_json(PaymentAccount.objects.filter(restaurant=request.tenant).first(), request)})

    def put(self, request):
        ser = AccountInput(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        acc = PaymentAccount.objects.filter(restaurant=request.tenant).first()
        if acc is None and not (d.get("access_token") and d.get("space_id")):
            raise serializers.ValidationError({"access_token": "Enter your Monime access token and space ID."})
        token = d.get("access_token") or (unseal(acc.access_token_enc) if acc else "")
        space = d.get("space_id") or (acc.space_id if acc else "")
        secret = d.get("webhook_secret") or (unseal(acc.webhook_secret_enc) if acc else "")
        fin = d["financial_account_id"] if "financial_account_id" in d else (acc.financial_account_id if acc else "")
        credentials_changed = bool(d.get("access_token") or d.get("space_id") or d.get("webhook_secret"))
        error = ""
        if credentials_changed or acc is None or not acc.verified_at:
            try:  # proves the token and space belong together before anything is saved
                MonimeProvider(Creds(token, space, secret)).balance(fin)
                verified = timezone.now()
            except ProviderError as exc:
                msg = str(exc)
                if msg.startswith("Monime HTTP 401") or msg.startswith("Monime HTTP 403"):
                    error = "Monime did not accept these credentials. Check the access token and space ID."
                elif msg.startswith("Could not tell which"):
                    error = msg
                else:
                    error = "Could not reach Monime to check these credentials. Try again."
        else:
            verified = acc.verified_at
        if error:
            raise serializers.ValidationError({"access_token": error})
        if acc is None:
            acc = PaymentAccount(restaurant=request.tenant, webhook_token=secrets.token_urlsafe(32))
        acc.space_id, acc.access_token_enc, acc.webhook_secret_enc, acc.financial_account_id = space, seal(token), seal(secret), fin
        acc.verified_at, acc.last_error, acc.updated_by = verified, "", request.user
        if "is_active" in d:
            acc.is_active = d["is_active"]
        if credentials_changed and acc.pk:
            acc.rotated_at = timezone.now()
        acc.save()
        audit("payment_account.updated", actor=request.user, restaurant=request.tenant, obj=acc, request=request,
              metadata={"changed": sorted(k for k in d if k not in ("access_token", "webhook_secret")) + [k for k in ("access_token", "webhook_secret") if k in d]})
        return Response({"success": True, "data": account_json(acc, request)})


def _page(qs):
    return [withdrawals.withdrawal_json(w) for w in qs.select_related("requested_by")[:100]]


class WithdrawalInput(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=1)
    provider_id = serializers.CharField(max_length=20)
    account_number = serializers.CharField(max_length=40)
    account_name = serializers.CharField(max_length=120, required=False, allow_blank=True)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)


class _Withdrawals(APIView):
    def owner(self, request):
        raise NotImplementedError

    def get(self, request):
        owner = self.owner(request)
        bal = withdrawals.balance_of(owner)
        return Response({"success": True, "data": {"balance": str(bal) if bal is not None else None, "currency": "SLE", "withdrawals": _page(Withdrawal.objects.filter(restaurant=owner))}})

    def post(self, request):
        ser = WithdrawalInput(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        w = withdrawals.request_withdrawal(restaurant=self.owner(request), user=request.user, amount=d["amount"], note=d.get("note", ""), request=request,
                                           destination={"provider_id": d["provider_id"], "account_number": d["account_number"], "account_name": d.get("account_name", "")})
        return Response({"success": True, "data": withdrawals.withdrawal_json(w)}, status=201)


class WithdrawalsView(_Withdrawals):
    """The restaurant's own withdrawals. Administrators only."""

    permission_classes = [IsRestaurantAdminOrAbove]

    def owner(self, request):
        return request.tenant


class PlatformWithdrawalsView(_Withdrawals):
    """The platform's own subscription revenue withdrawals. Platform administrators only."""

    permission_classes = [IsPlatformAdminOnPlatformHost]

    def owner(self, request):
        return None


class WithdrawalRefreshView(APIView):
    permission_classes = [IsRestaurantAdminOrAbove]

    def post(self, request, pk):
        w = Withdrawal.objects.filter(pk=pk, restaurant=request.tenant).first()
        if w is None:
            raise NotFound()
        return Response({"success": True, "data": withdrawals.withdrawal_json(withdrawals.settle(w))})


class PlatformWithdrawalRefreshView(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]

    def post(self, request, pk):
        w = Withdrawal.objects.filter(pk=pk, restaurant__isnull=True).first()
        if w is None:
            raise NotFound()
        return Response({"success": True, "data": withdrawals.withdrawal_json(withdrawals.settle(w))})
