"""Tenant resolution from the validated request hostname.

* Platform hosts (PLATFORM_HOSTS), path /<slug>/...  -> restaurant by slug; the slug is stripped from `path_info`
  so every route works unchanged (`/alpha/api/v1/orders/` is served as `/api/v1/orders/` for restaurant alpha)
* Platform hosts, any other path                    -> request.tenant = None, request.is_platform = True
* any other host                                    -> verified RestaurantDomain (an optional custom domain)
There is no wildcard-subdomain routing. Unknown hosts get 404; suspended restaurants get 403. The tenant is never read from a
header or a client-supplied body field; the slug in the URL path is public (like a hostname) and every permission is still checked
against the user's membership of that restaurant.
"""
from django.conf import settings
from django.http import HttpResponseNotFound, JsonResponse

from .tenancy import reset_current_tenant, set_current_tenant

EXEMPT_PREFIXES = ("/healthz", "/readyz")
PAGE_BLOCKED = ("/api/", "/ws/", "/django-admin", "/media/", "/robots.txt", "/sitemap.xml")  # never served for an unavailable restaurant


def _deny(status, code, message):
    return JsonResponse({"success": False, "error": {"code": code, "message": message}}, status=status)


def _not_found(request):
    """The one answer for every address that is not (or is no longer) valid: nothing says whether it ever existed."""
    if request.path_info.startswith("/api/") or "/api/" in request.path_info[:6]:
        resp = _deny(404, "not_found", "Not found.")
    else:
        resp = HttpResponseNotFound("<!doctype html><meta name=robots content=noindex><title>Not found</title><h1>Not found</h1>")
    resp["Cache-Control"] = "no-store"
    resp["X-Platform-Access"] = "invalid"  # lets the admin screen notice a stale address and go back to the public site; says nothing else
    return resp


def resolve_host(host):
    """Return (is_platform, restaurant_or_None, found) for the hostname alone (platform host or verified custom domain)."""
    from apps.tenants.models import RestaurantDomain

    host = host.split(":")[0].lower().rstrip(".")
    if host in settings.PLATFORM_HOSTS:
        return True, None, True
    domain = RestaurantDomain.objects.select_related("restaurant").filter(hostname=host, is_verified=True).first()
    return False, (domain.restaurant if domain else None), domain is not None


class TenantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.tenant = None
        request.is_platform = False
        if request.path.startswith(EXEMPT_PREFIXES) or request.path.startswith("/django-admin"):
            return self.get_response(request)

        is_platform, restaurant, found = resolve_host(request.get_host())
        if not found:
            return _deny(404, "unknown_host", "Unknown host.")
        request.platform_key = None
        key_token = None
        if is_platform:
            from apps.accounts import platform_access as pa

            if pa.enforced():
                # The platform administration lives under /<secret>/ ; without a live secret it simply does not exist.
                first = request.path_info.split("/", 2)[1] if request.path_info.count("/") >= 1 else ""
                if pa.SECRET_RE.match(first):
                    key = pa.lookup(first)
                    if key is not None:
                        parts = request.path_info.split("/", 2)
                        request.path_info = "/" + (parts[2] if len(parts) > 2 else "")
                        request.platform_key = key
                        key_token = pa.set_current(key)
                    elif not self._is_slug(first):
                        return _not_found(request)  # unknown, expired or revoked secret: the same answer as any other missing page
                elif request.path_info.startswith("/api/") and not pa.is_public_path(request.path_info):
                    if not self._restaurant_from_path(request, peek=True):
                        return _not_found(request)  # an administration API without the secret
                elif pa.is_hidden_page(request.path_info):
                    request.platform_page_hidden = True  # the page view answers 404
            if request.platform_key is not None:
                restaurant = None
            else:
                restaurant = self._restaurant_from_path(request)
            is_platform = restaurant is None
        if restaurant is not None and restaurant.status != "active":
            return self._unavailable(request, restaurant)
        request.is_platform, request.tenant = is_platform, restaurant
        if restaurant is not None:
            from apps.billing import access

            refused = access.gate(request, restaurant)  # inactive subscription, or a module the plan does not include
            if refused is not None:
                return refused
        token = set_current_tenant(restaurant)
        try:
            response = self.get_response(request)
            if request.platform_key is not None:  # nothing about the administration is cached, indexed, framed or leaked in a Referer
                response["Cache-Control"] = "no-store"
                response["Referrer-Policy"] = "no-referrer"
                response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
                response["X-Content-Type-Options"] = "nosniff"
                response["X-Frame-Options"] = "DENY"
            return response
        finally:
            reset_current_tenant(token)
            if key_token is not None:
                from apps.accounts import platform_access as pa

                pa.reset_current(key_token)


    def _unavailable(self, request, restaurant):
        """A suspended or deleted restaurant. Browsers asking for a page are given the website's own "unavailable" page (no restaurant data
        is attached to the request); everything else, the API above all, gets a structured answer the website can recognise."""
        kind = "deleted" if restaurant.status == "deleted" else "suspended"
        if request.method == "GET" and not request.path_info.startswith(PAGE_BLOCKED):
            request.tenant, request.is_platform, request.tenant_unavailable = None, False, kind
            return self.get_response(request)
        if kind == "deleted":
            return _deny(410, "restaurant_deleted", "This restaurant is no longer available.")
        return _deny(403, "restaurant_suspended", "This restaurant is currently unavailable.")

    @staticmethod
    def _is_slug(value):
        from apps.tenants.models import Restaurant

        return Restaurant.unscoped_objects.filter(slug=value).exists()

    @staticmethod
    def _restaurant_from_path(request, peek=False):
        """/<slug>/rest... on a platform host: return the restaurant and strip the slug from path_info (not when only peeking)."""
        from apps.tenants.models import RESERVED_SLUGS, Restaurant

        parts = request.path_info.split("/", 2)  # ["", slug, rest]
        slug = parts[1] if len(parts) > 1 else ""
        if not slug or slug in RESERVED_SLUGS or "." in slug:
            return None
        restaurant = Restaurant.unscoped_objects.filter(slug=slug).first()
        if restaurant is None:
            return None
        if peek:
            return restaurant
        request.path_info = "/" + (parts[2] if len(parts) > 2 else "")
        request.tenant_prefix = f"/{slug}"
        return restaurant


class MaintenanceMiddleware:
    """While a platform restore is running every request except the health checks gets a 503 (clients retry later)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith(EXEMPT_PREFIXES):
            from django.core.cache import cache

            if cache.get("platform-maintenance"):
                resp = _deny(503, "maintenance", "The platform is being restored from a backup. Please try again in a few minutes.")
                resp["Retry-After"] = "120"
                return resp
        return self.get_response(request)
