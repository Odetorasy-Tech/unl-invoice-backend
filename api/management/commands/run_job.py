"""
Runs a scheduled job. Used by the ECS scheduled tasks (EventBridge Scheduler):

    python manage.py run_job weekly-report
    python manage.py run_job reminders
    python manage.py run_job weekly-sap

A job does nothing when switched off in Settings -> Automations, unless --force.
"""
import json

from django.core.management.base import BaseCommand

from api.reports.jobs import JOBS, run


class Command(BaseCommand):
    help = "Run a scheduled job: " + ", ".join(JOBS)

    def add_arguments(self, parser):
        parser.add_argument("job", choices=JOBS)
        parser.add_argument("--force", action="store_true", help="Run even if switched off")

    def handle(self, *args, **o):
        result = run(o["job"], force=o["force"])
        # scheduled runs have no user: record them under the job's name
        from api.models import AuditLog

        AuditLog.objects.create(
            user_email=f"system: {o['job']}", method="JOB", path=f"scheduled/{o['job']}", status_code=200,
            object_type="job", summary=json.loads(json.dumps(result, default=str)) if isinstance(result, dict) else None,
        )
        self.stdout.write(json.dumps(result, default=str))
