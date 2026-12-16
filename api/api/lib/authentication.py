from rest_framework import authentication, permissions

from api.models import AppUser

from . import sessions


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
