"""Statement-of-account (ageing) email addresses per client, and the STATEMENT email template."""
from django.db import migrations, models

SUBJECT = "Statement of account - {{clientName}} - {{asOf}}"
BODY = (
    "Dear Sir/Madam,\n\nPlease find attached our statement of account as at {{asOf}}.\n\n"
    "Total outstanding: {{totalOutstanding}}\nOf which overdue: {{totalOverdue}}\n\n"
    "Kindly let us know of any invoice you have not received.\n\nKind regards,\n{{senderName}}\n{{companyName}}"
)


def seed(apps, schema_editor):
    T = apps.get_model("api", "EmailTemplate")
    if not T.objects.filter(client__isnull=True, document_type="STATEMENT").exists():
        T.objects.create(client=None, document_type="STATEMENT", subject=SUBJECT, body=BODY)


def unseed(apps, schema_editor):
    apps.get_model("api", "EmailTemplate").objects.filter(document_type="STATEMENT").delete()


class Migration(migrations.Migration):
    dependencies = [("api", "0014_service_entries_proforma")]

    operations = [
        migrations.AddField(
            model_name="clientemailsettings", name="statement_to_emails",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="clientemailsettings", name="statement_cc_emails",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.RunPython(seed, unseed),
    ]
