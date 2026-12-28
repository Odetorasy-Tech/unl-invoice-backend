"""
Pending postings and pending payments across invoices, location invoices
and debit notes.

Posting status (invoices and location invoices):
  PENDING  - not posted and not in any SAP upload batch yet
  UPLOADED - in an upload batch, waiting for SAP's sales order number
  POSTED   - posted (set by hand, bulk, or by importing SAP's result files)
Payment: amount due vs the payments ledger (gross amounts settled).
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db.models import Sum

from api.models import (
    Client,
    DebitNote,
    DebitNotePayment,
    Invoice,
    InvoicePayment,
    LocationInvoice,
    LocationInvoicePayment,
    SapUploadItem,
)

LAGOS = ZoneInfo("Africa/Lagos")
ZERO = Decimal(0)


def today():
    from datetime import datetime

    return datetime.now(LAGOS).date()


def _clients():
    return {c.id: c for c in Client.objects.all()}


def _uploads(document_type, ids):
    out = {}
    for item in (
        SapUploadItem.objects.filter(document_type=document_type, document_id__in=ids)
        .select_related("batch")
        .order_by("created_at")
    ):
        out[item.document_id] = item  # latest wins
    return out


def _paid_sums(model, fk, ids):
    return {
        row[fk]: row["s"] or ZERO
        for row in model.objects.filter(**{f"{fk}__in": ids}).values(fk).annotate(s=Sum("gross_amount"))
    }


def invoice_amount_due(inv: Invoice) -> Decimal:
    return (inv.split_amount or ZERO) + inv.vat if inv.is_split else inv.total


def _rows(client_id=None, currency=None):
    """Yields (doc_type, obj, client, currency, amount_due) for invoices and location invoices."""
    clients = _clients()
    inv_qs = Invoice.objects.all()
    loc_qs = LocationInvoice.objects.all()
    if client_id:
        inv_qs, loc_qs = inv_qs.filter(client_id=client_id), loc_qs.filter(client_id=client_id)
    for inv in inv_qs:
        cur = inv.split_currency if inv.is_split and inv.split_currency else inv.currency
        if currency and cur != currency:
            continue
        yield "INVOICE", inv, clients.get(inv.client_id), cur, invoice_amount_due(inv)
    for inv in loc_qs:
        if currency and inv.currency != currency:
            continue
        yield "LOCATION_INVOICE", inv, clients.get(inv.client_id), inv.currency, inv.total


def _description(doc_type, obj):
    if doc_type == "INVOICE":
        return obj.description or ((obj.line_items or [{}])[0] or {}).get("description") or ""
    if doc_type == "LOCATION_INVOICE":
        return f"{obj.location_name} {'Catering' if obj.kind == 'CATERING' else 'Rig rate'} - {obj.period}"
    return obj.description


def pending_postings(client_id=None, currency=None, status=None):
    from api.sap.service import is_rejected

    rows = [r for r in _rows(client_id, currency) if not r[1].posted]
    uploads = {
        "INVOICE": _uploads("INVOICE", [r[1].id for r in rows if r[0] == "INVOICE"]),
        "LOCATION_INVOICE": _uploads("LOCATION_INVOICE", [r[1].id for r in rows if r[0] == "LOCATION_INVOICE"]),
    }
    out = []
    for doc_type, obj, client, cur, amount in rows:
        up = uploads[doc_type].get(obj.id)
        st = "UPLOADED" if up else "PENDING"
        if is_rejected(obj):
            continue  # rejected by the client: not for SAP until resubmitted
        if status and st != status:
            continue
        out.append(
            {
                "documentType": doc_type,
                "id": obj.id,
                "invoiceNumber": obj.invoice_number,
                "invoiceDate": obj.invoice_date,
                "clientId": obj.client_id,
                "clientCode": client.code if client else None,
                "clientName": client.name if client else None,
                "description": _description(doc_type, obj),
                "currency": cur,
                "amount": float(amount),
                "sentDate": obj.sent_date,
                "postingStatus": st,
                "uploadBatchId": up.batch_id if up else None,
                "uploadedAt": up.batch.created_at.isoformat() if up else None,
                # SENDING / UNCERTAIN: a direct SAP send is running or its answer was lost (check SAP first)
                "sapSendState": getattr(obj, "sap_send_state", None),
            }
        )
    out.sort(key=lambda r: (r["postingStatus"], r["invoiceDate"] or "", r["invoiceNumber"]))
    return out


def _bucket(days_overdue):
    if days_overdue is None:
        return "No due date"
    if days_overdue <= 0:
        return "Not due"
    if days_overdue <= 30:
        return "1-30 days"
    if days_overdue <= 60:
        return "31-60 days"
    if days_overdue <= 90:
        return "61-90 days"
    return "Over 90 days"


def pending_payments(client_id=None, currency=None, stage="all"):
    """
    stage: "all" (every unpaid document), "sent" (sent to the client),
    "posted" (posted in SAP).
    """
    t = today()
    rows = [r for r in _rows(client_id, currency) if not r[1].paid]
    inv_paid = _paid_sums(InvoicePayment, "invoice_id", [r[1].id for r in rows if r[0] == "INVOICE"])
    loc_paid = _paid_sums(
        LocationInvoicePayment, "location_invoice_id", [r[1].id for r in rows if r[0] == "LOCATION_INVOICE"]
    )
    items = [(d, o, c, cur, amt, (inv_paid if d == "INVOICE" else loc_paid).get(o.id, ZERO)) for d, o, c, cur, amt in rows]

    dn_qs = DebitNote.objects.filter(paid=False)
    if client_id:
        dn_qs = dn_qs.filter(client_id=client_id)
    if currency:
        dn_qs = dn_qs.filter(currency=currency)
    dns = list(dn_qs)
    dn_paid = _paid_sums(DebitNotePayment, "debit_note_id", [d.id for d in dns])
    clients = _clients()
    items += [("DEBIT_NOTE", d, clients.get(d.client_id), d.currency, d.amount, dn_paid.get(d.id, ZERO)) for d in dns]

    out = []
    for doc_type, obj, client, cur, amount, received in items:
        posted = getattr(obj, "posted", None)
        if stage == "sent" and not obj.sent_date:
            continue
        if stage == "posted" and not posted:
            continue
        due = getattr(obj, "due_date", None)
        days = (t - date.fromisoformat(due[:10])).days if due else None
        outstanding = amount - received
        out.append(
            {
                "documentType": doc_type,
                "id": obj.id,
                "number": getattr(obj, "invoice_number", None) or getattr(obj, "debit_note_number", None),
                "date": getattr(obj, "invoice_date", None) or getattr(obj, "date", None),
                "clientId": obj.client_id,
                "clientCode": client.code if client else None,
                "clientName": client.name if client else None,
                "description": _description(doc_type, obj),
                "currency": cur,
                "amountDue": float(amount),
                "received": float(received),
                "outstanding": float(outstanding),
                "sentDate": obj.sent_date,
                "dueDate": due,
                "daysOverdue": days if days and days > 0 else 0 if days is not None else None,
                "aging": _bucket(days),
                "posted": posted,
                "sapSalesOrderNumber": getattr(obj, "sap_sales_order_number", None),
            }
        )
    out.sort(key=lambda r: (-(r["daysOverdue"] or -1), r["clientCode"] or "", r["number"] or ""))
    return out


def totals(rows, amount_key):
    by = defaultdict(lambda: {"count": 0, "amount": 0.0})
    for r in rows:
        b = by[r["currency"]]
        b["count"] += 1
        b["amount"] += r[amount_key]
    return {k: {"count": v["count"], "amount": round(v["amount"], 2)} for k, v in by.items()}


def aging_totals(rows):
    by = defaultdict(lambda: defaultdict(float))
    for r in rows:
        by[r["currency"]][r["aging"]] += r["outstanding"]
    return {cur: {k: round(v, 2) for k, v in buckets.items()} for cur, buckets in by.items()}
