"""
Limits on guessing passwords and MFA codes. Failed attempts are stored in the database (all
API containers share it). A key that fails too often inside the window is refused until the
window has passed.
"""
from datetime import timedelta

from django.utils import timezone

from api.lib.errors import ApiError

WINDOW = timedelta(minutes=15)
LIMITS = {
    "login-email": 5,   # wrong passwords for one email
    "login-ip": 30,     # wrong passwords from one network address (all emails)
    "mfa-user": 5,      # wrong 6-digit codes for one person
}
MESSAGE = "Too many wrong attempts. Wait 15 minutes and try again, or ask an admin to reset your password."


def _key(kind: str, value) -> str:
    return f"{kind}:{str(value or '').strip().lower()}"[:200]


def check(kind: str, value):
    """Refuses (429) while this key is over its limit."""
    from api.models import AuthThrottle

    since = timezone.now() - WINDOW
    if AuthThrottle.objects.filter(key=_key(kind, value), at__gte=since).count() >= LIMITS[kind]:
        raise ApiError(MESSAGE, 429)


def fail(kind: str, value):
    from api.models import AuthThrottle

    AuthThrottle.objects.create(key=_key(kind, value), at=timezone.now())
    # keep the table small
    AuthThrottle.objects.filter(at__lt=timezone.now() - WINDOW * 4).delete()


def clear(kind: str, value):
    from api.models import AuthThrottle

    AuthThrottle.objects.filter(key=_key(kind, value)).delete()
