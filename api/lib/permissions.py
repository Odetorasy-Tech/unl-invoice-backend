"""
Who can do what. Roles, lowest to highest: VIEWER < PREPARER < APPROVER < ADMIN.

- VIEWER   reads everything (except users and the audit log).
- PREPARER also creates and edits invoices, location invoices, debit notes,
           WCCs and their documents, and emails them.
- APPROVER also records payments, posted/paid/sent tracking, SAP batches and
           results, deletes documents, runs reminders/jobs, edits locations.
- ADMIN    also settings: company, clients, bank accounts, email/SAP setup,
           automations, users, and reads the audit log.

Rules are matched top to bottom on (method, path under /api/); the first
match decides the minimum role. Your own account (/api/auth/...) is always
allowed once logged in.
"""
import re

from rest_framework import permissions

from api.models import AppUser

RANK = {"VIEWER": 0, "PREPARER": 1, "APPROVER": 2, "ADMIN": 3}
READ = {"GET", "HEAD", "OPTIONS"}
WRITE = {"POST", "PUT", "PATCH", "DELETE"}
ANY = READ | WRITE

RULES = [
    (ANY, r"^auth/", "VIEWER"),
    (ANY, r"^(push|me/digest)(/|$)", "VIEWER"),  # your own notifications on your own devices
    (ANY, r"^(users|audit-logs)(/|$)", "ADMIN"),
    (READ, r".*", "VIEWER"),
    # settings & master data
    (WRITE, r"^settings/", "ADMIN"),
    (WRITE, r"^clients(/\d+)?$", "ADMIN"),
    (WRITE, r"^clients/\d+/(default-bank-accounts|email-settings|sap|report-settings)$", "ADMIN"),
    (WRITE, r"^bank-accounts", "ADMIN"),
    (WRITE, r"^email/(settings|templates|test|microsoft)", "ADMIN"),
    (WRITE, r"^sap/(settings|connection|sales-units|products)", "ADMIN"),
    (WRITE, r"^automation/settings$", "ADMIN"),
    (WRITE, r"^(locations|location-rates|location-catering-prices|location-payment-splits)", "APPROVER"),
    # money, posting, SAP, jobs
    (WRITE, r"/payments$", "APPROVER"),
    (WRITE, r"/tracking$", "APPROVER"),
    (WRITE, r"^tracking/", "APPROVER"),
    (WRITE, r"^sap/(batches|results|direct)", "APPROVER"),
    (WRITE, r"^(reminders|automation|reports)/", "APPROVER"),
    ({"DELETE"}, r".*", "APPROVER"),
    # documents
    (WRITE, r".*", "PREPARER"),
]
COMPILED = [(methods, re.compile(pattern), role) for methods, pattern, role in RULES]


def required_role(method: str, path: str) -> str:
    sub = path.split("/api/", 1)[-1].strip("/")
    for methods, pattern, role in COMPILED:
        if method in methods and pattern.search(sub):
            return role
    return "ADMIN"


def has_role(user, role: str) -> bool:
    return isinstance(user, AppUser) and RANK.get(user.role or "VIEWER", 0) >= RANK[role]


ROLE_LABEL = {"VIEWER": "Viewer", "PREPARER": "Preparer", "APPROVER": "Approver", "ADMIN": "Admin"}


def denied_message(user, needed: str) -> str:
    have = ROLE_LABEL.get(getattr(user, "role", None) or "VIEWER", "Viewer")
    return (
        f"Only a {ROLE_LABEL[needed]} or higher can do this. Your role is {have}. "
        "Ask an admin to change your role in Settings > Users if you need it."
    )


class RoleAccess(permissions.BasePermission):
    message = "Your role doesn't allow this. Ask an admin."

    def has_permission(self, request, view):
        if not isinstance(request.user, AppUser):
            return False
        needed = required_role(request.method, request.path)
        if has_role(request.user, needed):
            return True
        self.message = denied_message(request.user, needed)  # DRF shows this to the user
        return False
