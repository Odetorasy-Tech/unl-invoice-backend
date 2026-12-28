from urllib.parse import urlsplit

from django.conf import settings
from rest_framework import authentication, exceptions, permissions

from api.models import AppUser

from . import sessions


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _origin(url: str) -> str:
    parts = urlsplit(url or "")
    return f"{parts.scheme}://{parts.netloc}".lower() if parts.scheme and parts.netloc else ""


def _check_same_site(request):
    """
    Cookie-authenticated changes must come from the app itself: either the app's own header
    (other sites cannot add it without the API's permission), or an Origin/Referer that is the
    app's address. Stops another website from posting forms with the user's login cookie.
    """
    if request.META.get("HTTP_X_REQUESTED_WITH"):
        return
    allowed = {_origin(u) for u in settings.CORS_ALLOWED_ORIGINS} | {_origin(u) for u in settings.CSRF_EXTRA_ORIGINS}
    allowed.discard("")
    origin = _origin(request.META.get("HTTP_ORIGIN", "")) or _origin(request.META.get("HTTP_REFERER", ""))
    if origin and origin in allowed:
        return
    raise exceptions.PermissionDenied("Request blocked: it did not come from the Uniterm app. Refresh the page and try again.")


class SessionTokenAuthentication(authentication.BaseAuthentication):
    """
    Attaches the user if a valid session token is present. An invalid or
    expired token does NOT reject the request by itself (public endpoints
    such as login must still work); it marks the cookie for clearing, and
    RequireAuth then returns 401 on protected endpoints. Same as Express.
    """

    def authenticate(self, request):
        raw = sessions.raw_token_from(request)
        if not raw:
            return None
        if request.method not in SAFE_METHODS and not request.META.get("HTTP_AUTHORIZATION"):
            _check_same_site(request)
        session = sessions.lookup(raw)
        if session is None:
            request._request.clear_sid_cookie = True
            return None
        return (session.user, session)

    def authenticate_header(self, request):
        return "Bearer"


class RequireAuth(permissions.BasePermission):
    def has_permission(self, request, view):
        return isinstance(request.user, AppUser)
