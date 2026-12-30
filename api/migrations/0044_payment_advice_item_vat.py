"""VAT withheld on each payment advice line; filled in from the knocked-off payments for existing advices."""
from django.db import migrations, models

SOURCES = [("INVOICE", "invoice_payments", "invoice_id"), ("LOCATION_INVOICE", "location_invoice_payments", "location_invoice_id"),
           ("DEBIT_NOTE", "debit_note_payments", "debit_note_id")]


def backfill(apps, schema_editor):
    with schema_editor.connection.cursor() as cur:
        for kind, ptable, fk in SOURCES:
            cur.execute(
                f"UPDATE payment_advice_items i SET vat = p.vat FROM payment_advices a, "
                f"(SELECT receipt_id, {fk} AS doc_id, SUM(COALESCE(vat_deducted, 0)) AS vat FROM {ptable} "
                f" WHERE receipt_id IS NOT NULL GROUP BY receipt_id, {fk}) p "
                "WHERE i.advice_id = a.id AND a.receipt_id = p.receipt_id AND i.document_type = %s "
                "AND i.document_id = p.doc_id AND p.vat <> 0",
                [kind])


class Migration(migrations.Migration):
    dependencies = [("api", "0043_only_knocked_off_payments_count")]

    operations = [
        migrations.AddField("paymentadviceitem", "vat", models.DecimalField(decimal_places=2, default=0, max_digits=20)),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
