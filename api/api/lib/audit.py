"""
Audit trail: every change made through the API (POST/PUT/PATCH/DELETE) is
recorded with who, when, what path, the result and the request body
(passwords, codes and secrets removed). Reads are not logged.
"""
import json
import logging
import re

from .sessions import client_ip

log = logging.getLogger(__name__)
SECRET_KEYS = re.compile(r"pass|code|secret|token|otp", re.I)
MAX_BODY = 8000
OBJECT_RE = re.compile(r"^/api/([a-z\-]+)(?:/([^/]+))?")


def _clean(value):
    if isinstance(value, dict):
        return {k: ("***" if SECRET_KEYS.search(k) else _clean(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value[:50]]
    return value


class AuditLogMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        body = None
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.path.startswith("/api/"):
            ctype = request.META.get("CONTENT_TYPE", "")
            if "application/json" in ctype:
                try:
                    body = json.loads(request.body or b"null")
                except Exception:  # noqa: BLE001
                    body = None
            elif "multipart" in ctype:
                body = {"files": "uploaded"}
        response = self.get_response(request)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.path.startswith("/api/"):
            try:
                self._record(request, response, body)
            except Exception:  # noqa: BLE001 - logging must never break a request
                log.exception("Could not write audit log")
        return response

    def _record(self, request, response, body):
        from api.models import AppUser, AuditLog

        user = getattr(request, "user", None)
        user = user if isinstance(user, AppUser) else None
        m = OBJECT_RE.match(request.path)
        summary = _clean(body)
        text = json.dumps(summary, default=str) if summary is not None else ""
        if len(text) > MAX_BODY:
            summary = {"truncated": text[:MAX_BODY]}
        email = user.email if user else None
        if not email and isinstance(body, dict) and request.path.startswith("/api/auth/login"):
            email = str(body.get("email") or "")[:320] or None  # failed/started logins
        AuditLog.objects.create(
            user_id=user.id if user else None,
            user_email=email,
            method=request.method,
            path=request.path[:2000],
            status_code=response.status_code,
            object_type=m.group(1) if m else None,
            object_id=(m.group(2) if m and m.group(2) and m.group(2)[0].isdigit() else None),
            summary=summary,
            ip_address=client_ip(request),
        )
