"""What happened to one document, newest first, in plain words: who did what and when.
Built from the audit log, emails, SAP batches and knock-offs."""
import re

from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib.errors import ApiError
from api.models import (
    AppUser, AuditLog, DebitNote, DebitNotePayment, EmailLog, Invoice, InvoicePayment, LocationInvoice,
    LocationInvoicePayment, SapUploadItem, ServiceEntry, Wcc,
)

KINDS = {
    # kind: (audit object_type, model manager, email document types, payment model + fk, SAP document type)
    "invoice": ("invoices", Invoice.all_objects, ("INVOICE",), (InvoicePayment, "invoice_id"), "INVOICE"),
    "location-invoice": ("location-invoices", LocationInvoice.objects, ("LOCATION_INVOICE",),
                         (LocationInvoicePayment, "location_invoice_id"), "LOCATION_INVOICE"),
    "debit-note": ("debit-notes", DebitNote.objects, ("DEBIT_NOTE",), (DebitNotePayment, "debit_note_id"), None),
    "wcc": ("wccs", Wcc.objects, ("WCC",), None, None),
}
FIELD_NAMES = {
    "sent_date": "sent date", "due_date": "due date", "paid": "paid", "posted": "in SAP", "total": "total",
    "sub_total": "sub total", "vat": "VAT", "currency": "currency", "client_id": "client",
    "sap_sales_order_number": "SAP sales order", "se_number": "SE", "invoice_number": "number",
    "payment_terms_days": "payment terms", "total_usd": "USD total", "total_ngn": "NGN total",
    "value_currency": "currency", "amount_usd": "USD amount", "amount_ngn": "NGN amount",
}


def _say(method: str, tail: str, body) -> str:
    """Plain words for one API change on the document. tail = the path after the document id."""
    body = body if isinstance(body, dict) else {}
    t = tail.strip("/")
    if t == "":
        return {"PUT": "Edited", "PATCH": "Edited", "DELETE": "Deleted", "POST": "Created"}.get(method, "Changed")
    if t == "tracking":
        bits = []
        for key, label in (("sentDate", "sent"), ("rejectedDate", "rejected"), ("resubmittedDate", "resubmitted"),
                           ("postedDate", "in SAP"), ("dueDate", "due")):
            if body.get(key):
                bits.append(f"{label} {str(body[key])[:10]}")
        return "Dates updated" + (f": {', '.join(bits)}" if bits else "")
    if t == "email":
        return "Email sent (see Email history)"
    if t == "email/request-approval":
        return "Sent for approval before emailing"
    if t == "sap":
        return "SAP choices changed"
    if t == "convert":
        return "Turned into an invoice"
    if t.startswith("documents"):
        if method == "DELETE":
            return "File removed"
        return "Files re-ordered" if t.endswith("reorder") else "File attached"
    if t == "payments":
        return "Payment recorded"
    if t.startswith("service-entries"):
        return "SE added or linked"
    if t == "invoicing-source":
        return "Invoicing source set"
    if t.startswith("line-items"):
        return "PO assigned to lines"
    return f"{method.title()} {t.replace('-', ' ')}"


def _changes(summary) -> str:
    ch = (summary or {}).get("changes") if isinstance(summary, dict) else None
    if not isinstance(ch, dict):
        return ""
    out = []
    for k, (old, new) in list(ch.items())[:6]:
        name = FIELD_NAMES.get(k, k.replace("_", " "))
        out.append(f"{name}: {old or '-'} to {new or '-'}")
    return "; ".join(out)


@api_view(["GET"])
def activity(request, kind, doc_id):
    if kind not in KINDS:
        raise ApiError("Unknown document type", 404)
    object_type, manager, email_types, pay, sap_type = KINDS[kind]
    doc = manager.filter(id=doc_id).first()
    if not doc:
        raise ApiError("Not found", 404)
    events = []
    names = {u.id: u.full_name for u in AppUser.objects.all()}

    created = getattr(doc, "created_at", None)
    if created:
        events.append({"at": created.isoformat(), "who": "", "what": "Created", "detail": "", "tone": "neutral"})

    tail_re = re.compile(rf"^/api/{re.escape(object_type)}/{doc_id}(/.*)?$")
    for a in AuditLog.objects.filter(object_type=object_type, object_id=str(doc_id), status_code__lt=400).order_by("id")[:500]:
        m = tail_re.match(a.path)
        if not m:
            continue
        if a.method == "POST" and not (m.group(1) or "").strip("/"):
            continue  # the create itself: shown from created_at
        summ = a.summary if isinstance(a.summary, dict) else {}
        what = _say(a.method, m.group(1) or "", summ.get("request") if "changes" in summ else summ)
        events.append({"at": a.created_at.isoformat(), "who": names.get(a.user_id) or a.user_email or "",
                       "what": what, "detail": _changes(a.summary), "tone": "neutral"})

    # invoices, location invoices and WCCs show their emails in their own Email history card
    email_types = email_types if kind == "debit-note" else ()
    for e in EmailLog.objects.filter(document_type__in=email_types, document_ids__contains=[doc_id]).order_by("id")[:100]:
        ok = e.status == "SENT"
        events.append({"at": e.created_at.isoformat(), "who": names.get(e.sent_by_user_id) or "",
                       "what": "Email sent" if ok else "Email failed",
                       "detail": f"To {', '.join(e.to_emails or [])}" + ("" if ok else f": {e.error or ''}"),
                       "tone": "good" if ok else "bad"})

    if sap_type:
        for it in SapUploadItem.objects.filter(document_type=sap_type, document_id=doc_id).select_related("batch"):
            events.append({"at": it.batch.created_at.isoformat(), "who": names.get(it.batch.created_by_user_id) or "",
                           "what": "Put in an SAP upload file", "detail": f"Batch {it.batch_id}", "tone": "neutral"})

    if pay:
        model, fk = pay
        for p in model.objects.filter(**{fk: doc_id}, receipt_id__isnull=False).order_by("id"):
            events.append({"at": p.created_at.isoformat(), "who": "", "what": "Payment knocked off",
                           "detail": f"{float(p.gross_amount):,.2f} on {p.payment_date}" + (f" · {p.reference}" if p.reference else ""),
                           "tone": "good"})

    if kind == "wcc":
        for se in ServiceEntry.objects.filter(wcc_id=doc_id):
            events.append({"at": se.created_at.isoformat(), "who": "", "what": f"SE {se.se_number} linked",
                           "detail": "", "tone": "neutral"})

    events.sort(key=lambda e: e["at"], reverse=True)
    return Response({"events": events[:300]})
