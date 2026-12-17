"""Receive payments: bank receipts, per-client deduction defaults, payment-advice request email."""
from decimal import Decimal

from django.db import migrations, models
from django.utils import timezone

SUBJECT = "Request for payment advice - {{clientName}} - {{amount}} received {{receivedDate}}"
BODY = (
    "Dear Sir/Madam,\n\nWe received {{amount}} from {{clientName}} on {{receivedDate}}"
    " (bank reference {{bankReference}}).\n\n"
    "Kindly send us the payment advice for this payment, showing the invoices paid and the deductions"
    " (VAT, WHT, NCD) taken.\n\nThe invoices we believe it covers:\n{{invoiceList}}\n\n"
    "Kind regards,\n{{senderName}}\n{{companyName}}"
)


def seed(apps, schema_editor):
    T = apps.get_model("api", "EmailTemplate")
    if not T.objects.filter(client__isnull=True, document_type="PAYMENT_ADVICE").exists():
        T.objects.create(client=None, document_type="PAYMENT_ADVICE", subject=SUBJECT, body=BODY)


def unseed(apps, schema_editor):
    apps.get_model("api", "EmailTemplate").objects.filter(document_type="PAYMENT_ADVICE").delete()


class Migration(migrations.Migration):
    dependencies = [("api", "0021_template_location")]

    operations = [
        migrations.CreateModel(
            name="ClientPaymentSettings",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("client_id", models.IntegerField(unique=True)),
                ("deducts_vat", models.BooleanField(default=False)),
                ("wht_percent", models.DecimalField(decimal_places=3, default=Decimal("5"), max_digits=6)),
                ("ncd_applies", models.BooleanField(default=False)),
                ("ncd_percent", models.DecimalField(decimal_places=3, default=Decimal("1"), max_digits=6)),
                ("deduction_base", models.CharField(default="MARKUP_ELSE_NET", max_length=20, choices=[
                    ("MARKUP_ELSE_NET", "Mark-up, or the amount before VAT when there is no mark-up"),
                    ("NET", "Amount before VAT")])),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "client_payment_settings"},
        ),
        migrations.CreateModel(
            name="Receipt",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("client_id", models.IntegerField(db_index=True)),
                ("currency", models.CharField(max_length=3)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=20)),
                ("received_date", models.DateField()),
                ("bank_reference", models.TextField(blank=True, default="")),
                ("payment_advice_number", models.TextField(blank=True, default="")),
                ("status", models.CharField(db_index=True, default="AWAITING_ADVICE", max_length=20)),
                ("items", models.JSONField(blank=True, default=list)),
                ("notes", models.TextField(blank=True, default="")),
                ("advice_requested_at", models.DateTimeField(blank=True, null=True)),
                ("created_by_user_id", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(default=timezone.now)),
                ("updated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "receipts"},
        ),
        migrations.RunSQL(
            """
            ALTER TABLE invoice_payments ADD COLUMN IF NOT EXISTS receipt_id integer NULL;
            ALTER TABLE location_invoice_payments ADD COLUMN IF NOT EXISTS receipt_id integer NULL;
            ALTER TABLE debit_note_payments ADD COLUMN IF NOT EXISTS receipt_id integer NULL;
            """,
            """
            ALTER TABLE invoice_payments DROP COLUMN IF EXISTS receipt_id;
            ALTER TABLE location_invoice_payments DROP COLUMN IF EXISTS receipt_id;
            ALTER TABLE debit_note_payments DROP COLUMN IF EXISTS receipt_id;
            """,
        ),
        migrations.RunPython(seed, unseed),
    ]
