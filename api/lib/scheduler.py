"""
In-app clock for the jobs whose time is set in Settings > Automations: the daily digest and the weekly
client statements. Runs inside the web server (no extra AWS schedule needed). Each server checks once a
minute; a job claims its time slot in scheduled_runs first, so it runs once however many servers there are.

Off unless the app runs under gunicorn (the live server) or SCHEDULER=on. SCHEDULER=off turns it off.
"""
import logging
import os
import sys
import threading
import time
from datetime import datetime

from django.db import IntegrityError, close_old_connections, transaction

log = logging.getLogger(__name__)
_started = False


def _now():
    from api.lib.tracking import LAGOS

    return datetime.now(LAGOS)


def claim(job: str, slot: str) -> bool:
    from api.models import ScheduledRun

    try:
        with transaction.atomic():
            ScheduledRun.objects.create(job=job, slot=slot)
        return True
    except IntegrityError:
        return False


def _finish(job, slot, result):
    from django.utils import timezone

    from api.models import ScheduledRun

    ScheduledRun.objects.filter(job=job, slot=slot).update(finished_at=timezone.now(), result=result or {})


def due_jobs(now, a) -> list[tuple[str, str]]:
    """(job, slot) pairs whose time it is now. Pure: easy to test."""
    out = []
    if now.hour == (a.digest_hour if a.digest_hour is not None else 7):
        out.append(("digest", now.date().isoformat()))
    if a.statements_enabled and now.weekday() == (a.statements_weekday or 0) and now.hour == (a.statements_hour or 0):
        y, w, _ = now.isocalendar()
        out.append(("statements", f"{y}-W{w:02d}"))
    return out


def tick():
    from api.models import AutomationSettings
    from api.reports.jobs import run

    close_old_connections()
    try:
        a = AutomationSettings.objects.filter(id=1).first()
        if not a:
            return
        for job, slot in due_jobs(_now(), a):
            if not claim(job, slot):
                continue
            try:
                result = run(job)
            except Exception as exc:  # noqa: BLE001
                log.exception("Scheduled job %s failed", job)
                result = {"error": str(exc)[:500]}
            _finish(job, slot, result if isinstance(result, dict) else {"result": str(result)[:500]})
    finally:
        close_old_connections()


def _loop():
    time.sleep(20)  # let the server finish starting
    while True:
        try:
            tick()
        except Exception:  # noqa: BLE001
            log.exception("Scheduler tick failed")
        time.sleep(60)


def maybe_start():
    global _started
    flag = os.environ.get("SCHEDULER", "").strip().lower()
    under_gunicorn = "gunicorn" in os.path.basename(sys.argv[0] if sys.argv else "")
    if _started or flag == "off" or not (flag == "on" or under_gunicorn):
        return
    _started = True
    threading.Thread(target=_loop, name="app-scheduler", daemon=True).start()
