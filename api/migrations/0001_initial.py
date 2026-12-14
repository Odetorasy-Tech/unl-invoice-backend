"""
New tables for default banks, email and SAP uploads (Django manages these).

The existing tables (clients, invoices, ...) stay unmanaged: Django never
creates or alters them. `clients` and `bank_accounts` appear below only as
state (managed=False) so the new tables can reference them.

The one change to an existing table is two nullable columns on
location_invoices for SAP references (RunSQL, IF NOT EXISTS).
"""
import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

DEFAULT_TEMPLATES = [
    (
        "INVOICE",
        "Invoice {{invoiceNumber}} - {{clientName}} - {{period}}",
        "Dear Sir/Madam,\n\nPlease find attached invoice {{invoiceNumber}} dated {{invoiceDate}} for {{period}}, "
        "amount {{currency}} {{amountDue}}.\n\nKind regards,\n{{senderName}}\n{{companyName}}",
    ),
    (
        "LOCATION_INVOICE",
        "Invoices {{invoiceNumbers}} - {{clientName}} - {{locationName}} - {{period}}",
        "Dear Sir/Madam,\n\nPlease find attached the following invoices for {{locationName}}, {{period}}:\n\n"
        "{{invoiceList}}\n\nKind regards,\n{{senderName}}\n{{companyName}}",
    ),
    (
        "WCC",
        "WCC - {{jobDescription}} - {{clientName}}",
        "Dear Sir/Madam,\n\nPlease find attached the Work Completion Certificate for {{jobDescription}} "
        "({{wellName}}), PO {{poNumber}}.\n\nKind regards,\n{{senderName}}\n{{companyName}}",
    ),
]

# Taken from the SAP upload files already used (batches 04-06).
# Only clients whose code exists in this database get a row; the rest are set
# in Settings -> SAP.
KNOWN_SAP_CLIENTS = {
    "BORR": dict(account_id="UNC103", sales_unit="U1110", main_product="6066", markup_product="6067", no_markup_product="6067"),
    "HELIX": dict(account_id="UNC107", sales_unit="U1120", main_product="6060", markup_product="6073", no_markup_product="6060"),
    "H-PTP": dict(account_id="9000240"),
    "HPTP": dict(account_id="9000240"),
    "SNEPCO": dict(account_id="9000366"),
}


def seed(apps, schema_editor):
    EmailSettings = apps.get_model("api", "EmailSettings")
    EmailTemplate = apps.get_model("api", "EmailTemplate")
    SapSettings = apps.get_model("api", "SapSettings")
    SapClientConfig = apps.get_model("api", "SapClientConfig")
    Client = apps.get_model("api", "Client")

    EmailSettings.objects.get_or_create(id=1, defaults={"general_cc": []})
    for doc_type, subject, body in DEFAULT_TEMPLATES:
        if not EmailTemplate.objects.filter(client__isnull=True, document_type=doc_type).exists():
            EmailTemplate.objects.create(client=None, document_type=doc_type, subject=subject, body=body)
    SapSettings.objects.get_or_create(id=1)
    for client in Client.objects.filter(code__in=list(KNOWN_SAP_CLIENTS)):
        SapClientConfig.objects.get_or_create(client_id=client.id, defaults=KNOWN_SAP_CLIENTS[client.code])


class Migration(migrations.Migration):
    initial = True
    dependencies = []

    operations = [
        # ---- existing tables, state only
        migrations.CreateModel(
            name="Client",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("code", models.TextField(unique=True)),
                ("name", models.TextField()),
                ("payment_terms_days", models.IntegerField(default=15)),
                ("address_lines", models.JSONField(default=list)),
                ("uses_wcc", models.BooleanField(default=False)),
                ("uses_catering_breakdown", models.BooleanField(default=False)),
                ("uses_rig_rate_breakdown", models.BooleanField(default=False)),
                ("wcc_vendor_number", models.TextField(blank=True, null=True)),
                ("wcc_agreement_no", models.TextField(blank=True, null=True)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "clients", "managed": False},
        ),
        migrations.CreateModel(
            name="BankAccount",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("bank_name", models.TextField()),
                ("bank_address", models.TextField(blank=True, null=True)),
                ("branch", models.TextField(blank=True, null=True)),
                ("account_name", models.TextField()),
                ("account_number", models.TextField()),
                ("sort_code", models.TextField(blank=True, null=True)),
                ("swift_code", models.TextField(blank=True, null=True)),
                ("aba_number", models.TextField(blank=True, null=True)),
                ("correspondent_bank_name", models.TextField(blank=True, null=True)),
                ("correspondent_bank_address", models.TextField(blank=True, null=True)),
                ("correspondent_account_number", models.TextField(blank=True, null=True)),
                ("correspondent_swift_code", models.TextField(blank=True, null=True)),
                ("currency", models.CharField(choices=[("NGN", "NGN"), ("USD", "USD")], max_length=3)),
                ("active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "bank_accounts", "managed": False},
        ),
        # ---- SAP references on location invoices (existing table)
        migrations.RunSQL(
            "ALTER TABLE location_invoices ADD COLUMN IF NOT EXISTS sap_sales_order_number text, "
            "ADD COLUMN IF NOT EXISTS sap_invoice_number text;",
            reverse_sql="ALTER TABLE location_invoices DROP COLUMN IF EXISTS sap_sales_order_number, "
            "DROP COLUMN IF EXISTS sap_invoice_number;",
        ),
        # ---- default bank per client per currency
        migrations.CreateModel(
            name="ClientDefaultBankAccount",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("currency", models.CharField(choices=[("NGN", "NGN"), ("USD", "USD")], max_length=3)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
                ("client", models.ForeignKey(db_column="client_id", on_delete=django.db.models.deletion.CASCADE, related_name="+", to="api.client")),
                ("bank_account", models.ForeignKey(db_column="bank_account_id", on_delete=django.db.models.deletion.CASCADE, related_name="+", to="api.bankaccount")),
            ],
            options={
                "db_table": "client_default_bank_accounts",
                "constraints": [
                    models.UniqueConstraint(fields=("client", "currency"), name="client_default_bank_accounts_client_currency_unique")
                ],
            },
        ),
        # ---- email
        migrations.CreateModel(
            name="EmailSettings",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("general_cc", models.JSONField(default=list)),
                ("reply_to", models.TextField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "email_settings"},
        ),
        migrations.CreateModel(
            name="ClientEmailSettings",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("to_emails", models.JSONField(default=list)),
                ("cc_emails", models.JSONField(default=list)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
                ("client", models.OneToOneField(db_column="client_id", on_delete=django.db.models.deletion.CASCADE, related_name="+", to="api.client")),
            ],
            options={"db_table": "client_email_settings"},
        ),
        migrations.CreateModel(
            name="EmailTemplate",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("document_type", models.CharField(max_length=20)),
                ("subject", models.TextField()),
                ("body", models.TextField()),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
                ("client", models.ForeignKey(blank=True, db_column="client_id", null=True, on_delete=django.db.models.deletion.CASCADE, related_name="+", to="api.client")),
            ],
            options={
                "db_table": "email_templates",
                "constraints": [
                    models.UniqueConstraint(condition=models.Q(("client__isnull", False)), fields=("client", "document_type"), name="email_templates_client_type_unique"),
                    models.UniqueConstraint(condition=models.Q(("client__isnull", True)), fields=("document_type",), name="email_templates_default_type_unique"),
                ],
            },
        ),
        migrations.CreateModel(
            name="EmailLog",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("document_type", models.CharField(max_length=20)),
                ("document_ids", models.JSONField(default=list)),
                ("sent_by_user_id", models.CharField(blank=True, max_length=64, null=True)),
                ("to_emails", models.JSONField(default=list)),
                ("cc_emails", models.JSONField(default=list)),
                ("subject", models.TextField()),
                ("body", models.TextField()),
                ("attachments", models.JSONField(default=list)),
                ("status", models.CharField(max_length=10)),
                ("error", models.TextField(blank=True, null=True)),
                ("created_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("client", models.ForeignKey(blank=True, db_column="client_id", null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="api.client")),
            ],
            options={"db_table": "email_logs"},
        ),
        # ---- SAP uploads
        migrations.CreateModel(
            name="SapSettings",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("ship_from", models.CharField(default="UN1000", max_length=20)),
                ("item_type", models.CharField(default="Service - fixed price (project)", max_length=60)),
                ("location_sales_unit", models.CharField(default="U2000", max_length=20)),
                ("catering_product_usd", models.CharField(blank=True, default="6003", max_length=20)),
                ("catering_product_ngn", models.CharField(blank=True, default="6005", max_length=20)),
                ("rig_rate_product_usd", models.CharField(blank=True, default="6001", max_length=20)),
                ("rig_rate_product_ngn", models.CharField(blank=True, default="", max_length=20)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "sap_settings"},
        ),
        migrations.CreateModel(
            name="SapClientConfig",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("account_id", models.CharField(max_length=20)),
                ("sales_unit", models.CharField(blank=True, default="", max_length=20)),
                ("main_product", models.CharField(blank=True, default="", max_length=20)),
                ("markup_product", models.CharField(blank=True, default="", max_length=20)),
                ("no_markup_product", models.CharField(blank=True, default="", max_length=20)),
                ("location_sales_unit", models.CharField(blank=True, default="", max_length=20)),
                ("catering_product_usd", models.CharField(blank=True, default="", max_length=20)),
                ("catering_product_ngn", models.CharField(blank=True, default="", max_length=20)),
                ("rig_rate_product_usd", models.CharField(blank=True, default="", max_length=20)),
                ("rig_rate_product_ngn", models.CharField(blank=True, default="", max_length=20)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
                ("client", models.OneToOneField(db_column="client_id", on_delete=django.db.models.deletion.CASCADE, related_name="+", to="api.client")),
            ],
            options={"db_table": "sap_client_configs"},
        ),
        migrations.CreateModel(
            name="SapUploadBatch",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("posting_date", models.DateField()),
                ("created_by_user_id", models.CharField(blank=True, max_length=64, null=True)),
                ("file_count", models.IntegerField(default=0)),
                ("object_path", models.TextField(blank=True, null=True)),
                ("created_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
            ],
            options={"db_table": "sap_upload_batches"},
        ),
        migrations.CreateModel(
            name="SapUploadItem",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("document_type", models.CharField(max_length=20)),
                ("document_id", models.IntegerField()),
                ("invoice_number", models.TextField()),
                ("filename", models.TextField()),
                ("sender_id", models.CharField(max_length=40)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("batch", models.ForeignKey(db_column="batch_id", on_delete=django.db.models.deletion.CASCADE, related_name="items", to="api.sapuploadbatch")),
            ],
            options={
                "db_table": "sap_upload_items",
                "indexes": [models.Index(fields=["document_type", "document_id"], name="sap_upload_items_doc_idx")],
            },
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
