"""Global data management: the platform's support team can find, correct, remove and bring back records of any restaurant.

Nothing is physically deleted here. "Remove" hides a record the way the restaurant's own screens do (an archived product, a suspended branch,
a deactivated member), so history that refers to it keeps working, and "restore" brings it back. Every change needs a reason, is audited
(who, which restaurant, which record, before and after) and the edited fields are an allow-list per kind, never raw model access.
"""
from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import Membership
from apps.accounts.permissions import IsPlatformAdminOnPlatformHost
from apps.catalog.models import Product
from apps.core.models import audit
from apps.core.phone import normalize_phone
from apps.tenants.models import Branch


def _phone(v):
    try:
        return normalize_phone(v)
    except ValueError as exc:
        raise serializers.ValidationError({"phone": str(exc)}) from exc


class Kind:
    name = ""
    editable: tuple = ()

    def qs(self):
        raise NotImplementedError

    def search(self, qs, q):
        return qs

    def row(self, o):
        raise NotImplementedError

    def removed(self, o):
        raise NotImplementedError

    def set_removed(self, o, value):
        raise NotImplementedError

    def restaurant_of(self, o):
        return o.restaurant

    def apply(self, o, data):
        for k, v in data.items():
            setattr(o, k, v)
        o.save()


class People(Kind):
    name, editable = "people", ("full_name", "phone")

    def qs(self):
        return Membership.objects.select_related("user", "restaurant")

    def search(self, qs, q):
        from django.db.models import Q

        return qs.filter(Q(user__email__icontains=q) | Q(user__full_name__icontains=q) | Q(user__phone__icontains=q))

    def row(self, m):
        return {"id": m.pk, "restaurant": m.restaurant.name, "restaurant_id": m.restaurant_id, "label": m.user.full_name or m.user.email, "detail": f"{m.user.email} · {m.role}",
                "full_name": m.user.full_name, "phone": m.user.phone, "removed": not m.is_active}

    def removed(self, m):
        return not m.is_active

    def set_removed(self, m, value):
        m.is_active = not value
        m.save(update_fields=["is_active"])

    def apply(self, m, data):  # a person's name and phone belong to their one account, which may also serve other restaurants
        if "phone" in data:
            data["phone"] = _phone(data["phone"])
        for k, v in data.items():
            setattr(m.user, k, v)
        m.user.save(update_fields=list(data))


class Branches(Kind):
    name, editable = "branches", ("name", "address", "phone", "email")

    def qs(self):
        return Branch.unscoped.select_related("restaurant")

    def search(self, qs, q):
        from django.db.models import Q

        return qs.filter(Q(name__icontains=q) | Q(code__icontains=q))

    def row(self, b):
        return {"id": b.pk, "restaurant": b.restaurant.name, "restaurant_id": b.restaurant_id, "label": b.name, "detail": f"{b.code} · {b.address}", "name": b.name, "address": b.address,
                "phone": b.phone, "email": b.email, "removed": b.status != "active"}

    def removed(self, b):
        return b.status != "active"

    def set_removed(self, b, value):
        b.status = "suspended" if value else "active"
        b.save(update_fields=["status"])

    def apply(self, b, data):
        if "phone" in data:
            data["phone"] = _phone(data["phone"])
        super().apply(b, data)


class Products(Kind):
    name, editable = "products", ("name", "description")

    def qs(self):
        return Product.unscoped.select_related("restaurant") if hasattr(Product, "unscoped") else Product.objects.select_related("restaurant")

    def search(self, qs, q):
        return qs.filter(name__icontains=q)

    def row(self, p):
        return {"id": p.pk, "restaurant": p.restaurant.name, "restaurant_id": p.restaurant_id, "label": p.name, "detail": f"{p.base_price}", "name": p.name, "removed": p.is_archived}

    def removed(self, p):
        return p.is_archived

    def set_removed(self, p, value):
        p.is_archived = value
        p.save(update_fields=["is_archived"])


KINDS = {k.name: k() for k in (People, Branches, Products)}


def _kind(name):
    k = KINDS.get(name)
    if k is None:
        raise NotFound()
    return k


class DataListView(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]

    def get(self, request, kind):
        k = _kind(kind)
        qs = k.qs()
        if request.query_params.get("restaurant"):
            qs = qs.filter(restaurant_id=request.query_params["restaurant"])
        if request.query_params.get("q"):
            qs = k.search(qs, request.query_params["q"].strip()[:100])
        state = request.query_params.get("state", "")
        rows = [k.row(o) for o in qs.order_by("-pk")[:300]]
        if state in ("removed", "present"):
            rows = [r for r in rows if r["removed"] == (state == "removed")]
        return Response({"success": True, "data": {"kinds": list(KINDS), "editable": list(k.editable), "results": rows[:100]}})


class DataItemView(APIView):
    permission_classes = [IsPlatformAdminOnPlatformHost]

    def _get(self, k, pk):
        o = k.qs().filter(pk=pk).first()
        if o is None:
            raise NotFound()
        return o

    def patch(self, request, kind, pk):
        k = _kind(kind)
        reason = str(request.data.get("reason", "")).strip()[:300]
        if not reason:
            raise serializers.ValidationError({"reason": "Give a reason for the change."})
        data = {f: str(request.data[f]).strip() for f in k.editable if f in request.data}
        if not data or any(not v for f, v in data.items() if f in ("name", "full_name")):
            raise serializers.ValidationError({"detail": "Nothing to change, or a required value is empty."})
        with transaction.atomic():
            o = self._get(k, pk)
            before = k.row(o)
            k.apply(o, dict(data))
            o = self._get(k, pk)
            after = k.row(o)
            audit("data.edited", actor=request.user, restaurant=k.restaurant_of(o), metadata={"kind": kind, "id": pk, "reason": reason,
                  "before": {f: before.get(f) for f in data}, "after": {f: after.get(f) for f in data}}, request=request)
        return Response({"success": True, "data": k.row(o)})

    def post(self, request, kind, pk):
        """Remove (hide) or restore a record."""
        k = _kind(kind)
        act = str(request.data.get("action", ""))
        reason = str(request.data.get("reason", "")).strip()[:300]
        if act not in ("remove", "restore") or not reason:
            raise serializers.ValidationError({"detail": "Choose remove or restore and give a reason."})
        with transaction.atomic():
            o = self._get(k, pk)
            if k.removed(o) == (act == "remove"):
                raise serializers.ValidationError({"detail": f"This record is already {'removed' if act == 'remove' else 'present'}."})
            k.set_removed(o, act == "remove")
            audit(f"data.{act}d", actor=request.user, restaurant=k.restaurant_of(o), metadata={"kind": kind, "id": pk, "reason": reason}, request=request)
        return Response({"success": True, "data": k.row(self._get(k, pk))})
