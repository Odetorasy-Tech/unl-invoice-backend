"""Supervisor approval before client emails go out."""
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0006_sap_connection")]

    operations = [
        migrations.AddField(
            model_name="emailsettings",
            name="approval_required",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="emailsettings",
            name="default_approver_user_id",
            field=models.CharField(blank=True, max_length=64, null=True),
        ),
        migrations.CreateModel(
            name="EmailApproval",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("document_type", models.CharField(max_length=20)),
                ("bundle_key", models.CharField(max_length=100)),
                ("document_ids", models.JSONField(default=list)),
                ("client_id", models.IntegerField()),
                ("summary", models.TextField(blank=True, default="")),
                ("requested_by_user_id", models.CharField(max_length=64)),
                ("approver_user_id", models.CharField(max_length=64)),
                ("to_emails", models.JSONField(default=list)),
                ("cc_emails", models.JSONField(default=list)),
                ("subject", models.TextField()),
                ("body", models.TextField(blank=True, default="")),
                ("mark_as_sent", models.BooleanField(default=True)),
                ("use_effective_quantity_only", models.BooleanField(default=False)),
                ("request_note", models.TextField(blank=True, default="")),
                ("status", models.CharField(default="PENDING", max_length=10)),
                ("decision_note", models.TextField(blank=True, default="")),
                ("decided_by_user_id", models.CharField(blank=True, max_length=64, null=True)),
                ("decided_at", models.DateTimeField(blank=True, null=True)),
                ("sent_log_id", models.IntegerField(blank=True, null=True)),
                ("error", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "db_table": "email_approvals",
                "indexes": [models.Index(fields=["status", "approver_user_id"], name="email_approvals_status_idx")],
            },
        ),
    ]
