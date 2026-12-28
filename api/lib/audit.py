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
# Hidden in the log. Only real secrets: "clientCode", "productCode" etc. stay readable.
SECRET_KEYS = re.compile(r"(password|passwd|secret|token|otp|mfacode|backupcodes?|apikey)$", re.I)
AUTH_PATH = "/api/auth/"  # here a bare "code" is the 6-digit login code

# Documents whose key fields are recorded as "before -> after" on every change.
TRACKED = re.compile(r"^/api/(invoices|location-invoices|debit-notes|wccs|clients|bank-accounts|service-entries|payment-advices)/(\d+)$")
TRACKED_FIELDS = (
    "invoice_number", "client_id", "currency", "sub_total", "vat", "total", "paid", "posted", "sent_date",
    "due_date", "payment_terms_days", "sap_sales_order_number", "se_number", "wcc_id", "amount_usd", "amount_ngn",
    "total_usd", "total_ngn", "value_currency", "status", "code", "name", "account_number", "currency_code",
)
MAX_BODY = 8000
OBJECT_RE = re.compile(r"^/api/([a-z\-]+)(?:/([^/]+))?")


def _clean(value, auth=False):
    if isinstance(value, dict):
        return {k: ("***" if SECRET_KEYS.search(k) or (auth and k.lower() == "code") else _clean(v, auth))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v, auth) for v in value[:50]]
    return value


def _model_for(kind):
    from api import models as m

    return {
        "invoices": m.Invoice.all_objects, "location-invoices": m.LocationInvoice.objects,
        "debit-notes": getattr(m, "DebitNote", None) and m.DebitNote.objects, "wccs": m.Wcc.objects,
        "clients": m.Client.objects, "bank-accounts": m.BankAccount.objects,
        "service-entries": m.ServiceEntry.objects, "payment-advices": m.PaymentAdvice.objects,
    }.get(kind)


def _snapshot(path):
    """Key fields of the document this request changes, or None."""
    m = TRACKED.match(path)
    if not m:
        return None
    try:
        manager = _model_for(m.group(1))
        obj = manager.filter(id=int(m.group(2))).first() if manager is not None else None
    except Exception:  # noqa: BLE001
        return None
    if obj is None:
        return None
    return {f: getattr(obj, f) for f in TRACKED_FIELDS if hasattr(obj, f)}


def _diff(before, after):
    if before is None:
        return None
    after = after or {}
    out = {}
    for k, old in before.items():
        new = after.get(k)
        if str(old) != str(new):
            out[k] = [None if old is None else str(old), None if new is None else str(new)]
    return out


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
        before = None
        if request.method in ("PUT", "PATCH", "DELETE", "POST"):
            try:
                before = _snapshot(request.path)
            except Exception:  # noqa: BLE001
                before = None
        response = self.get_response(request)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.path.startswith("/api/"):
            try:
                changes = _diff(before, _snapshot(request.path)) if before is not None else None
                self._record(request, response, body, changes)
            except Exception:  # noqa: BLE001 - logging must never break a request
                log.exception("Could not write audit log")
        return response

    def _record(self, request, response, body, changes=None):
        from api.models import AppUser, AuditLog

        user = getattr(request, "user", None)
        user = user if isinstance(user, AppUser) else None
        m = OBJECT_RE.match(request.path)
        summary = _clean(body, request.path.startswith(AUTH_PATH))
        if changes:  # "field": [before, after] for the document's key fields
            summary = {"changes": changes, "request": summary}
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
