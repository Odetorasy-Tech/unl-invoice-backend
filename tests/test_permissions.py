import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

try:
    from api.lib.permissions import required_role
except Exception:  # Django not installed in this environment
    import pathlib
    import re
    import types

    src = pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "permissions.py"
    code = src.read_text().replace("from rest_framework import permissions", "").replace("from api.models import AppUser", "AppUser = object")
    code = re.sub(r"class RoleAccess.*", "", code, flags=re.S)
    mod = types.ModuleType("perm")
    exec(code, mod.__dict__)
    required_role = mod.required_role


def test_rules():
    assert required_role("GET", "/api/invoices") == "VIEWER"
    assert required_role("POST", "/api/invoices") == "PREPARER"
    assert required_role("PUT", "/api/invoices/5") == "PREPARER"
    assert required_role("POST", "/api/invoices/5/email") == "PREPARER"
    assert required_role("POST", "/api/invoices/5/payments") == "APPROVER"
    assert required_role("PATCH", "/api/location-invoices/5/tracking") == "APPROVER"
    assert required_role("DELETE", "/api/invoices/5") == "APPROVER"
    assert required_role("POST", "/api/sap/batches") == "APPROVER"
    assert required_role("PUT", "/api/clients/3") == "ADMIN"
    assert required_role("PUT", "/api/clients/3/sap") == "ADMIN"
    assert required_role("GET", "/api/users") == "ADMIN"
    assert required_role("GET", "/api/audit-logs") == "ADMIN"
    assert required_role("PATCH", "/api/auth/profile") == "VIEWER"
    assert required_role("POST", "/api/wccs/2/line-items/assign-po") == "PREPARER"
    assert required_role("PUT", "/api/location-rates/2") == "APPROVER"
    assert required_role("POST", "/api/storage/uploads/request-url") == "PREPARER"
    assert required_role("POST", "/api/reports/weekly/send") == "APPROVER"
    assert required_role("PUT", "/api/automation/settings") == "ADMIN"
    assert required_role("POST", "/api/automation/run/weekly-sap") == "APPROVER"
    assert required_role("PUT", "/api/clients/3/report-settings") == "ADMIN"
    assert required_role("POST", "/api/invoices/bulk") == "PREPARER"
    assert required_role("GET", "/api/invoices/bulk/template") == "VIEWER"
    assert required_role("POST", "/api/sap/connection") == "ADMIN"
    assert required_role("POST", "/api/sap/direct") == "APPROVER"
    assert required_role("POST", "/api/approvals/3/approve") == "PREPARER"
    assert required_role("POST", "/api/approvals/send") == "PREPARER"
    assert required_role("POST", "/api/invoices/3/email/request-approval") == "PREPARER"
    assert required_role("POST", "/api/sap/products") == "ADMIN"
    assert required_role("DELETE", "/api/sap/sales-units/2") == "ADMIN"
    assert required_role("POST", "/api/sap/project-tasks") == "ADMIN"
    assert required_role("PUT", "/api/sap/project-tasks/4") == "ADMIN"
