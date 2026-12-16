"""
Service entries (WCC -> SE -> invoice), WCC excess knock-offs, and pro forma
invoices (a flag on the existing, unmanaged invoices table).
"""
from django.db import migrations, models
from django.utils import timezone

PROFORMA_TEMPLATE = (
    "Pro forma invoice {{invoiceNumber}} - {{clientName}} - {{period}}",
    "Dear Sir/Madam,\n\nPlease find attached pro forma invoice {{invoiceNumber}} dated {{invoiceDate}} "
    "for {{period}}, amount {{currency}} {{amountDue}}.\n\nKind regards,\n{{senderName}}\n{{companyName}}",
)


def seed_template(apps, schema_editor):
    EmailTemplate = apps.get_model("api", "EmailTemplate")
    if not EmailTemplate.objects.filter(client__isnull=True, document_type="PROFORMA").exists():
        EmailTemplate.objects.create(client=None, document_type="PROFORMA",
                                     subject=PROFORMA_TEMPLATE[0], body=PROFORMA_TEMPLATE[1])


def unseed_template(apps, schema_editor):
    apps.get_model("api", "EmailTemplate").objects.filter(document_type="PROFORMA").delete()


class Migration(migrations.Migration):
    dependencies = [("api", "0013_remove_sap_project_tasks")]

    operations = [
        migrations.RunSQL(
            "ALTER TABLE invoices ADD COLUMN IF NOT EXISTS is_proforma boolean NOT NULL DEFAULT false;",
            "ALTER TABLE invoices DROP COLUMN IF EXISTS is_proforma;",
        ),
        migrations.CreateModel(
            name="ServiceEntry",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("se_number", models.CharField(max_length=60, unique=True)),
                ("client_id", models.IntegerField(blank=True, db_index=True, null=True)),
                ("wcc_id", models.IntegerField(blank=True, db_index=True, null=True)),
                ("po_number", models.TextField(blank=True, default="")),
                ("amount_usd", models.DecimalField(blank=True, decimal_places=2, max_digits=20, null=True)),
                ("amount_ngn", models.DecimalField(blank=True, decimal_places=2, max_digits=20, null=True)),
                ("se_date", models.DateField(blank=True, null=True)),
                ("notes", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=timezone.now)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "service_entries"},
        ),
        migrations.CreateModel(
            name="WccExcessApplication",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("from_wcc_id", models.IntegerField(db_index=True)),
                ("to_wcc_id", models.IntegerField(db_index=True)),
                ("currency", models.CharField(max_length=3)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=20)),
                ("note", models.TextField(blank=True, default="")),
                ("created_by_user_id", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=timezone.now)),
            ],
            options={"db_table": "wcc_excess_applications"},
        ),
        migrations.RunPython(seed_template, unseed_template),
    ]
