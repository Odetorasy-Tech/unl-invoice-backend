"""
Roles on users, audit log, automation settings, report labels, reminder
switch per client, and the default overdue-reminder email template.

Existing users become ADMIN so nobody loses access; change roles in
Settings -> Users. New users default to PREPARER.
"""
import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

REMINDER_SUBJECT = "Overdue invoices - {{clientName}} - {{totalOverdue}}"
REMINDER_BODY = (
    "Dear Sir/Madam,\n\nOur records show the following invoices are past their due date:\n\n"
    "{{overdueList}}\n\nTotal overdue: {{totalOverdue}}\n\n"
    "Kindly arrange payment or let us know if any of these has already been paid. "
    "A statement is attached.\n\nKind regards,\n{{senderName}}\n{{companyName}}"
)

# From the Monday report rules already in use.
KNOWN_REPORT_SETTINGS = {
    "SPDC": {"label": "Renaissance", "split_keywords": []},
    "SNEPCO": {"label": "SNEPCO", "split_keywords": ["NATT", "Q7000"]},
}


def seed(apps, schema_editor):
    EmailTemplate = apps.get_model("api", "EmailTemplate")
    AutomationSettings = apps.get_model("api", "AutomationSettings")
    ClientReportSettings = apps.get_model("api", "ClientReportSettings")
    Client = apps.get_model("api", "Client")

    if not EmailTemplate.objects.filter(client__isnull=True, document_type="REMINDER").exists():
        EmailTemplate.objects.create(client=None, document_type="REMINDER", subject=REMINDER_SUBJECT, body=REMINDER_BODY)
    AutomationSettings.objects.get_or_create(id=1)
    for client in Client.objects.filter(code__in=list(KNOWN_REPORT_SETTINGS)):
        ClientReportSettings.objects.get_or_create(client_id=client.id, defaults=KNOWN_REPORT_SETTINGS[client.code])


class Migration(migrations.Migration):
    dependencies = [("api", "0001_initial")]

    operations = [
        migrations.RunSQL(
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS role varchar(10) NOT NULL DEFAULT 'ADMIN'; "
            "ALTER TABLE users ALTER COLUMN role SET DEFAULT 'PREPARER';",
            reverse_sql="ALTER TABLE users DROP COLUMN IF EXISTS role;",
        ),
        migrations.AddField(
            model_name="clientemailsettings",
            name="reminders_enabled",
            field=models.BooleanField(default=True),
        ),
        migrations.CreateModel(
            name="AuditLog",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("user_id", models.CharField(blank=True, max_length=64, null=True)),
                ("user_email", models.CharField(blank=True, max_length=320, null=True)),
                ("method", models.CharField(max_length=10)),
                ("path", models.TextField()),
                ("status_code", models.IntegerField()),
                ("object_type", models.CharField(blank=True, max_length=40, null=True)),
                ("object_id", models.CharField(blank=True, max_length=64, null=True)),
                ("summary", models.JSONField(blank=True, null=True)),
                ("ip_address", models.CharField(blank=True, max_length=100, null=True)),
                ("created_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
            ],
            options={
                "db_table": "audit_logs",
                "indexes": [models.Index(fields=["object_type", "object_id"], name="audit_logs_object_idx")],
            },
        ),
        migrations.CreateModel(
            name="AutomationSettings",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("reminders_enabled", models.BooleanField(default=False)),
                ("reminder_min_days_overdue", models.IntegerField(default=1)),
                ("weekly_report_enabled", models.BooleanField(default=False)),
                ("weekly_report_recipients", models.JSONField(default=list)),
                ("weekly_sap_enabled", models.BooleanField(default=False)),
                ("sap_batch_recipients", models.JSONField(default=list)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "automation_settings"},
        ),
        migrations.CreateModel(
            name="ClientReportSettings",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("label", models.CharField(blank=True, default="", max_length=100)),
                ("split_keywords", models.JSONField(default=list)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
                ("client", models.OneToOneField(db_column="client_id", on_delete=django.db.models.deletion.CASCADE, related_name="+", to="api.client")),
            ],
            options={"db_table": "client_report_settings"},
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
