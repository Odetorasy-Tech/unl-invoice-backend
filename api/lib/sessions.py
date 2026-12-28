"""
Login sessions - same contract as the Express app:
raw random token in the HttpOnly `sid` cookie (or `Authorization: Bearer`),
only its SHA-256 hex stored in the `sessions` table. Existing sessions keep
working after the switch.
"""
import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from api.models import Session

COOKIE = "sid"


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def client_ip(request) -> str | None:
    fwd = request.META.get("HTTP_X_FORWARDED_FOR")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def create_session(user, request):
    raw = secrets.token_hex(32)
    expires_at = timezone.now() + timedelta(days=settings.SESSION_TTL_DAYS)
    Session.objects.create(
        last_seen_at=timezone.now(),
        user_id=user.id,
        token=hash_token(raw),
        expires_at=expires_at,
        user_agent=(request.META.get("HTTP_USER_AGENT") or None),
        ip_address=client_ip(request),
    )
    return raw, expires_at


def raw_token_from(request) -> str | None:
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if header.startswith("Bearer "):
        return header[7:]
    return request.COOKIES.get(COOKIE)


def lookup(raw: str):
    """Valid session (with user) or None. Expired or idle rows are deleted."""
    session = Session.objects.select_related("user").filter(token=hash_token(raw)).first()
    if session is None:
        return None
    now = timezone.now()
    idle = timedelta(hours=settings.SESSION_IDLE_HOURS)
    if session.expires_at < now or (session.last_seen_at and now - session.last_seen_at > idle):
        session.delete()
        return None
    # one small write at most every 5 minutes
    if not session.last_seen_at or now - session.last_seen_at > timedelta(minutes=5):
        Session.objects.filter(id=session.id).update(last_seen_at=now)
    return session


def prune_expired():
    Session.objects.filter(expires_at__lt=timezone.now()).delete()


def set_cookie(response, raw, expires_at):
    response.set_cookie(
        COOKIE,
        raw,
        expires=expires_at,
        path="/",
        secure=True,
        httponly=True,
        samesite=settings.COOKIE_SAME_SITE,
    )


def clear_cookie(response):
    response.delete_cookie(COOKIE, path="/", samesite=settings.COOKIE_SAME_SITE)
