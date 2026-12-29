"""
Every payment gets a payment advice with our own number (PA-YYYY-NNNN):
- source: LOGGED (logged by hand), RECEIPT (made when a bank receipt is knocked off),
  DOCUMENT (made when a payment is recorded straight on an invoice or debit note);
- backfill: a RECEIPT advice for each knocked-off receipt that has none, and a DOCUMENT advice for
  each payment line that came from no receipt. Numbered per year, in date order, after the last
  number already used. Documents themselves are not changed.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.db import migrations, models
from django.utils import timezone

# (type, document table, payment table, fk column, number column, currency expression)
SOURCES = [
    ("INVOICE", "invoices", "invoice_payments", "invoice_id", "invoice_number",
     "CASE WHEN d.is_split AND d.split_currency IS NOT NULL THEN d.split_currency::text ELSE d.currency::text END"),
    ("LOCATION_INVOICE", "location_invoices", "location_invoice_payments", "location_invoice_id", "invoice_number",
     "d.currency::text"),
    ("DEBIT_NOTE", "debit_notes", "debit_note_payments", "debit_note_id", "debit_note_number", "d.currency::text"),
]


def _d(v):
    return Decimal(str(v or 0)).quantize(Decimal("0.01"))


def _year(value, fallback):
    try:
        return int(str(value)[:4])
    except (TypeError, ValueError):
        return fallback


def backfill(apps, schema_editor):
    # Plain SQL for the legacy tables: they are not managed by these migrations.
    Advice = apps.get_model("api", "PaymentAdvice")
    Item = apps.get_model("api", "PaymentAdviceItem")
    Receipt = apps.get_model("api", "Receipt")
    this_year = timezone.localdate().year
    # advices made by Receive Payment before this change were marked only in their note
    Advice.objects.filter(notes="Logged from Receive Payment").update(source="RECEIPT")

    last = defaultdict(int)
    for iid in Advice.objects.values_list("internal_id", flat=True):
        try:
            _, y, n = iid.split("-")
            last[int(y)] = max(last[int(y)], int(n))
        except ValueError:
            continue

    linked = set(Advice.objects.exclude(receipt_id__isnull=True).values_list("receipt_id", flat=True))
    todo = []  # (date text, sort key, advice fields, [items])
    lines_by_receipt = defaultdict(list)
    with schema_editor.connection.cursor() as cur:
        for kind, dtable, ptable, fk, numcol, curexpr in SOURCES:
            cur.execute(
                f"SELECT p.id, p.payment_date, p.gross_amount, p.wht_amount, p.ncd_amount, p.net_amount_received, "
                f"p.reference, p.receipt_id, d.id, d.client_id, d.{numcol}, {curexpr} "
                f"FROM {ptable} p JOIN {dtable} d ON d.id = p.{fk} ORDER BY p.payment_date, p.id")
            for pid, pdate, gross, wht, ncd, net, ref, receipt_id, did, client_id, number, currency in cur.fetchall():
                item = dict(document_type=kind, document_id=did, gross=_d(gross), wht=_d(wht), ncd=_d(ncd), net=_d(net))
                if receipt_id:
                    lines_by_receipt[receipt_id].append(item)
                    continue
                day = str(pdate or "")[:10]
                ref = (ref or "").strip()
                todo.append((day, (kind, pid), dict(
                    client_id=client_id, client_advice_number="", currency=currency or "NGN",
                    advice_date=day or None, amount=item["net"], source="DOCUMENT", payment_type=kind,
                    payment_line_id=pid,
                    notes=f"Payment recorded on {number or ''}" + (f" (reference {ref})" if ref else "")), [item]))

    for r in Receipt.objects.filter(status="ALLOCATED").exclude(id__in=linked).order_by("received_date", "id"):
        items = lines_by_receipt.get(r.id) or []
        if not items:
            continue
        todo.append((r.received_date.isoformat(), ("R", r.id), dict(
            client_id=r.client_id, client_advice_number=(r.payment_advice_number or "").strip(), currency=r.currency,
            advice_date=r.received_date, amount=sum((i["net"] for i in items), Decimal(0)), receipt_id=r.id,
            source="RECEIPT", notes="Made from the knocked-off payment"), items))

    todo.sort(key=lambda t: (t[0], str(t[1])))
    for date_text, _, fields, items in todo:
        if fields.get("advice_date") and len(str(fields["advice_date"])) == 10:
            try:
                date.fromisoformat(str(fields["advice_date"]))
            except ValueError:
                fields["advice_date"] = None
        y = _year(date_text, this_year)
        last[y] += 1
        a = Advice.objects.create(internal_id=f"PA-{y}-{last[y]:04d}", **fields)
        Item.objects.bulk_create([Item(advice_id=a.id, **i) for i in items])


class Migration(migrations.Migration):
    dependencies = [("api", "0039_receipt_internal_id")]

    operations = [
        migrations.AddField("paymentadvice", "source",
                            models.CharField(max_length=10, default="LOGGED", db_index=True)),
        migrations.AddField("paymentadvice", "payment_type", models.CharField(max_length=20, blank=True, default="")),
        migrations.AddField("paymentadvice", "payment_line_id", models.IntegerField(null=True, blank=True)),
        migrations.AddIndex("paymentadvice",
                            models.Index(fields=["payment_type", "payment_line_id"], name="pa_payment_line_idx")),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
