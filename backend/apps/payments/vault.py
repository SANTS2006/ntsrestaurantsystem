"""Encryption of payment-provider credentials at rest (Fernet).

The key comes from PAYMENT_CREDENTIALS_KEY (generate one with ``python manage.py generate_backup_key`` and keep it in the environment, never
in code). Without it a key is derived from the Django secret key, which works but ties the credentials to that secret: set the variable
in production. Credentials are only ever decrypted in memory to call the provider; they are never logged, returned by the API or audited.
"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet():
    key = getattr(settings, "PAYMENT_CREDENTIALS_KEY", "") or base64.urlsafe_b64encode(hashlib.sha256(("payment-credentials:" + settings.SECRET_KEY).encode()).digest()).decode()
    return Fernet(key.encode())


def seal(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode() if value else ""


def unseal(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return ""  # key changed or data damaged: treated as "not configured" rather than crashing a payment


def hint(value: str) -> str:
    """Safe-to-show tail of a secret, e.g. ``…d4f9``. Short values show nothing."""
    return f"…{value[-4:]}" if len(value) >= 12 else ""
