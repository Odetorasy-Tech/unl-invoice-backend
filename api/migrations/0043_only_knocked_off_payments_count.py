"""
Only payments knocked off on Receive Payment count.

- Payment lines that did not come from a bank receipt (typed on a document, or taken from an offline
  tracker) are moved to archived_payments, with every column, and removed from use.
- Each invoice, location invoice and debit note is paid only if its knocked-off payments cover it;
  a "paid" mark without that is moved to archived_payments too and the document becomes unpaid.
- The payment advices made for those payments (source DOCUMENT) are cancelled.
Nothing is deleted for good: archived_payments keeps what was there.
"""
import json
from decimal import Decimal

from django.db import migrations, models
from django.utils import timezone

SOURCES = [  # type, document table, payment table, fk column, number column
    ("INVOICE", "invoices", "invoice_payments", "invoice_id", "invoice_number"),
    ("LOCATION_INVOICE", "location_invoices", "location_invoice_payments", "location_invoice_id", "invoice_number"),
    ("DEBIT_NOTE", "debit_notes", "debit_note_payments", "debit_note_id", "debit_note_number"),
]
CENT = Decimal("0.01")


def _plain(v):
    if isinstance(v, Decimal):
        return str(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def _due(kind, doc_id):
    """Amount due, from the app's own rules (split invoices pay their share)."""
    from api.lib import receipts
    from api.models import DebitNote, Invoice, LocationInvoice

    model = {"INVOICE": Invoice, "LOCATION_INVOICE": LocationInvoice, "DEBIT_NOTE": DebitNote}[kind]
    obj = model.objects.filter(id=doc_id).first() if kind != "INVOICE" else Invoice.all_objects.filter(id=doc_id).first()
    return receipts._figures(kind, obj)[2] if obj else None


def forward(apps, schema_editor):
    Archived = apps.get_model("api", "ArchivedPayment")
    Advice = apps.get_model("api", "PaymentAdvice")
    now = timezone.now()
    with schema_editor.connection.cursor() as cur:
        for kind, dtable, ptable, fk, numcol in SOURCES:
            # 1. payment lines without a bank receipt
            cur.execute(f"SELECT p.*, d.{numcol} AS _number FROM {ptable} p LEFT JOIN {dtable} d ON d.id = p.{fk} "
                        "WHERE p.receipt_id IS NULL")
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            Archived.objects.bulk_create([
                Archived(kind="PAYMENT", document_type=kind, document_id=r[fk] or 0, document_number=r.pop("_number") or "",
                         row=json.loads(json.dumps({k: _plain(v) for k, v in r.items()})), archived_at=now)
                for r in rows], batch_size=500)
            if rows:
                cur.execute(f"DELETE FROM {ptable} WHERE receipt_id IS NULL")

            # 2. paid marks: paid only when knocked-off payments cover the document
            cur.execute(f"SELECT d.id, d.{numcol}, COALESCE(SUM(p.gross_amount), 0) FROM {dtable} d "
                        f"LEFT JOIN {ptable} p ON p.{fk} = d.id WHERE d.paid GROUP BY d.id, d.{numcol}")
            unpay = []
            for doc_id, number, knocked in cur.fetchall():
                due = _due(kind, doc_id) if knocked else None
                if knocked and due is not None and Decimal(str(knocked)) >= due - CENT:
                    continue
                unpay.append((doc_id, number))
            extra = ", paid_date = NULL" if kind == "DEBIT_NOTE" else ""
            for doc_id, number in unpay:
                Archived.objects.create(kind="PAID_FLAG", document_type=kind, document_id=doc_id,
                                        document_number=number or "", row={"paid": True}, archived_at=now)
            for i in range(0, len(unpay), 500):
                ids = [d for d, _ in unpay[i:i + 500]]
                cur.execute(f"UPDATE {dtable} SET paid = false{extra} WHERE id = ANY(%s)", [ids])

    # 3. advices that belonged to those payments
    for a in Advice.objects.filter(source="DOCUMENT", cancelled_at__isnull=True):
        a.cancelled_at = now
        a.notes = (a.notes + " · " if a.notes else "") + "Cancelled: only payments knocked off on Receive Payment count"
        a.save(update_fields=["cancelled_at", "notes"])


class Migration(migrations.Migration):
    dependencies = [("api", "0042_se_excess_items")]

    operations = [
        migrations.CreateModel(
            name="ArchivedPayment",
            fields=[
                ("id", models.AutoField(primary_key=True, serialize=False)),
                ("kind", models.CharField(max_length=10)),
                ("document_type", models.CharField(max_length=20)),
                ("document_id", models.IntegerField(db_index=True)),
                ("document_number", models.TextField(blank=True, default="")),
                ("row", models.JSONField(default=dict)),
                ("archived_at", models.DateTimeField(default=timezone.now)),
            ],
            options={"db_table": "archived_payments"},
        ),
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
