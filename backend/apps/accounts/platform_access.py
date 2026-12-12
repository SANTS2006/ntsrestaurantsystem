"""The platform administration's secret address.

Platform administration lives under a random 32-character prefix: ``/<secret>/login``, ``/<secret>/admin/...``, ``/<secret>/api/v1/...``.
The secret is created by the server only when someone clicks the empty navbar five times, is stored only as a keyed hash, and stops
working at logout, at expiry or when revoked. It is an extra barrier in front of the normal sign-in, never a substitute for it: possession
of the address proves nothing, and every platform endpoint still requires a signed-in, active platform administrator of the right role.

Lifecycle of a key: *pending* (issued, nobody signed in yet: short life) -> *bound* to the administrator who signed in through it (session
life) -> *revoked* (logout) or *expired*. A revoked or expired key is never valid again.
"""
import contextvars
import hashlib
import hmac
import re
import secrets
import string
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import PlatformAccessKey

ALPHABET = string.ascii_letters + string.digits
SECRET_RE = re.compile(r"^[A-Za-z0-9]{32}$")
LENGTH = 32
MAX_PENDING = 50  # unused keys alive at once: bounds what automated requests can create

# What the platform host serves without the secret: the public website and the machine endpoints (health, cron, payment webhooks).
PUBLIC_API = ("/api/v1/platform/public/", "/api/v1/website/public/", "/api/v1/system/cron/", "/api/v1/payments/webhooks/",
              "/api/v1/auth/platform-access/")
HIDDEN_PAGES = ("admin", "login", "forgot-password", "setup-password")  # pages of the administration: not found without the secret

_current: contextvars.ContextVar = contextvars.ContextVar("platform_key", default=None)


def enforced() -> bool:
    return bool(settings.PLATFORM_ACCESS_ENFORCED)


def digest(secret: str) -> str:
    """Keyed hash (HMAC-SHA256 with a key derived from the server secret): a copy of the database cannot be used to rebuild a URL."""
    key = hashlib.sha256(("platform-access:" + settings.SECRET_KEY).encode()).digest()
    return hmac.new(key, secret.encode(), hashlib.sha256).hexdigest()


def is_public_path(path: str) -> bool:
    if path.startswith("/api/"):
        return path.startswith(PUBLIC_API)
    if path.startswith("/ws/"):
        return False
    return True  # pages, static files, media, robots, sitemap; hidden pages are answered 404 by the page view


def is_hidden_page(path: str) -> bool:
    first = path.split("/", 2)[1].lower() if "/" in path else ""
    return first in HIDDEN_PAGES


def issue(ip_hash: str = "") -> str:
    """Create a new pending key and return the secret (the only time it exists in plaintext). Raises RuntimeError when too many are pending."""
    now = timezone.now()
    with transaction.atomic():
        PlatformAccessKey.objects.filter(expires_at__lt=now - timedelta(days=1)).delete()  # housekeeping: long-expired rows
        if PlatformAccessKey.objects.filter(user__isnull=True, revoked_at__isnull=True, expires_at__gt=now).count() >= MAX_PENDING:
            raise RuntimeError("too many pending keys")
        secret = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))  # CSPRNG
        PlatformAccessKey.objects.create(key_hash=digest(secret), expires_at=now + timedelta(minutes=settings.PLATFORM_ACCESS_PENDING_MINUTES), ip_hash=ip_hash)
    return secret


def lookup(secret: str):
    """The live key for this secret, or None (unknown, expired, revoked, or its administrator is no longer active)."""
    if not SECRET_RE.match(secret or ""):
        return None
    key = PlatformAccessKey.objects.select_related("user").filter(key_hash=digest(secret)).first()
    if key is None or key.revoked_at is not None or key.expires_at <= timezone.now():
        return None
    if key.user_id and not (key.user.is_active and key.user.is_platform_admin):
        return None
    return key


def bind(user) -> None:
    """Called when an administrator has signed in through the current key: the key now belongs to them and lasts for the session."""
    key = _current.get()
    if key is None or not user.is_platform_admin:
        return
    with transaction.atomic():
        row = PlatformAccessKey.objects.select_for_update().get(pk=key.pk)
        if row.revoked_at is None and row.user_id is None:
            row.user = user
            row.bound_at = timezone.now()
            row.expires_at = row.bound_at + timedelta(hours=settings.PLATFORM_ACCESS_SESSION_HOURS)
            row.save(update_fields=["user", "bound_at", "expires_at"])


def revoke_for(user, reason="logout") -> int:
    return PlatformAccessKey.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now(), revoke_reason=reason)


def set_current(key):
    return _current.set(key)


def reset_current(token):
    _current.reset(token)
