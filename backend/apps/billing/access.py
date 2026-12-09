"""Where a restaurant's subscription is enforced on every request.

* `gate()` runs in the tenant middleware for API calls: it refuses changes to an inactive restaurant, and modules the plan leaves out.
* `check_signed_in()` runs when a token is checked: nobody but the restaurant's administrator may use an inactive restaurant, so
  sessions issued before the suspension stop working at once (nothing is deleted, nothing needs to be revoked one by one).
* `login_blocked()` is the sign-in message for staff and customers.
"""
from django.http import JsonResponse
from rest_framework.exceptions import PermissionDenied

from . import services

SAFE = ("GET", "HEAD", "OPTIONS")
INACTIVE_MESSAGE = "Your organization's subscription is currently inactive. Please contact your organization administrator."
# what an inactive restaurant still answers: signing in and out, billing, payment confirmations
OPEN_PREFIXES = ("/api/v1/auth/", "/api/v1/billing/", "/api/v1/payments/webhooks/", "/api/v1/notifications/", "/api/v1/restaurants/current/")
NO_NEW_ACCOUNTS = ("/api/v1/auth/register/", "/api/v1/auth/google/")


def _deny(status, code, message, **extra):
    return JsonResponse({"success": False, "error": {"code": code, "message": message, "details": extra or None}}, status=status)


def gate(request, restaurant):
    """A JSON refusal, or None to let the request through."""
    path = request.path_info
    if not path.startswith("/api/"):
        return None
    state = services.state_of(restaurant)
    request._billing = state
    if not state["operational"] and request.method not in SAFE:
        if path.startswith(NO_NEW_ACCOUNTS) or not path.startswith(OPEN_PREFIXES):
            return _deny(403, "subscription_inactive", INACTIVE_MESSAGE)
    for prefix, feature in services.FEATURE_PREFIXES.items():
        if path.startswith(prefix) and not services.has_feature(restaurant, feature):
            return _deny(403, "feature_not_in_plan", f"{services.FEATURES[feature]} is not included in your plan.", feature=feature, action="upgrade_plan")
    return None


def _is_admin(user, restaurant):
    from apps.accounts.models import Membership, Role

    m = Membership.objects.filter(user=user, restaurant=restaurant, is_active=True).prefetch_related("extra_roles").first()
    return bool(m and Role.RESTAURANT_ADMIN in m.roles)


def check_signed_in(request, user):
    """Called for every authenticated request. Raises when the restaurant is inactive and the caller may not use it."""
    restaurant = getattr(request, "tenant", None)
    if restaurant is None or user.is_platform_admin:
        return
    state = getattr(request, "_billing", None) or services.state_of(restaurant)
    if state["operational"]:
        return
    if _is_admin(user, restaurant) and request.path_info.startswith(OPEN_PREFIXES):
        return
    raise PermissionDenied(INACTIVE_MESSAGE, code="subscription_inactive")


def login_blocked(request, user):
    restaurant = getattr(request, "tenant", None)
    if restaurant is None or user.is_platform_admin:
        return False
    return not services.state_of(restaurant)["operational"] and not _is_admin(user, restaurant)
