"""
Unpaid documents showed "Payment advice" because an advice number was still written on them
(from old payments, the offline tracker, or an advice since cancelled). A document now shows an
advice number only if a live payment advice in the app names it; the old numbers are kept in
archived_payments (kind ADVICE_NO).
"""
from django.db import migrations
from django.utils import timezone

SOURCES = [("INVOICE", "invoices", "invoice_number"), ("LOCATION_INVOICE", "location_invoices", "invoice_number"),
           ("DEBIT_NOTE", "debit_notes", "debit_note_number")]


def forward(apps, schema_editor):
    Archived = apps.get_model("api", "ArchivedPayment")
    now = timezone.now()
    with schema_editor.connection.cursor() as cur:
        for kind, table, numcol in SOURCES:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s "
                        "AND column_name = 'payment_advice_number'", [table])
            if not cur.fetchone():
                continue
            cur.execute(
                f"SELECT d.id, d.{numcol}, d.payment_advice_number FROM {table} d "
                "WHERE NOT d.paid AND COALESCE(d.payment_advice_number, '') <> '' AND NOT EXISTS ("
                "  SELECT 1 FROM payment_advice_items i JOIN payment_advices a ON a.id = i.advice_id "
                "  WHERE i.document_type = %s AND i.document_id = d.id AND a.cancelled_at IS NULL)",
                [kind])
            rows = cur.fetchall()
            Archived.objects.bulk_create([
                Archived(kind="ADVICE_NO", document_type=kind, document_id=i, document_number=n or "",
                         row={"payment_advice_number": pa}, archived_at=now) for i, n, pa in rows], batch_size=500)
            ids = [r[0] for r in rows]
            for k in range(0, len(ids), 500):
                cur.execute(f"UPDATE {table} SET payment_advice_number = NULL WHERE id = ANY(%s)", [ids[k:k + 500]])


class Migration(migrations.Migration):
    dependencies = [("api", "0044_payment_advice_item_vat")]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
