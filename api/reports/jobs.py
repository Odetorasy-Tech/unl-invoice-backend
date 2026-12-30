"""Scheduled jobs. Each checks its own on/off switch in Automation settings."""
import logging

from api.models import AutomationSettings

from .reminders import send_reminders
from .sap_weekly import run_weekly_sap
from .weekly import send_weekly_report

log = logging.getLogger(__name__)


def automation():
    obj, _ = AutomationSettings.objects.get_or_create(id=1)
    return obj


def run(name: str, force: bool = False):
    a = automation()
    if name == "reminders":
        if not (a.reminders_enabled or force):
            return {"job": name, "status": "DISABLED"}
        return {"job": name, "results": send_reminders()}
    if name == "weekly-report":
        if not (a.weekly_report_enabled or force):
            return {"job": name, "status": "DISABLED"}
        return {"job": name, **send_weekly_report()}
    if name == "digest":
        from .digest import send_digest

        return {"job": name, **send_digest()}
    if name == "statements":
        if not (a.statements_enabled or force):
            return {"job": name, "status": "DISABLED"}
        ids = set(a.statements_client_ids or [])
        if not ids:
            return {"job": name, "status": "NO_CLIENTS", "results": []}
        from .ageing import send_statements

        return {"job": name, "results": send_statements(ids)}
    if name == "weekly-sap":
        if not (a.weekly_sap_enabled or force):
            return {"job": name, "status": "DISABLED"}
        return {"job": name, **run_weekly_sap()}
    raise ValueError(f"Unknown job {name!r}")


JOBS = ("reminders", "weekly-report", "weekly-sap", "digest", "statements")
