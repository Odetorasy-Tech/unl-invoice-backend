"""
Document flow: from a WCC (or pro forma invoice) through its SEs to the invoices, and each
invoice's journey: posted to SAP, sent, payment advice, bank receipt (knocked off), paid.

    WCC / PFI  ->  SE  ->  Invoice  ->  Posted to SAP  ->  Sent  ->  Payment advice  ->  Receipt  ->  Paid

Opened from any of them (a WCC, an SE, an invoice or a location invoice), it finds the rest:
an invoice finds its SE by SE number, an SE finds the WCC/PFI it was issued against.
"""
from api.lib import payment_advices as pa
from api.lib import service_entries as se_lib
from api.models import (
    EmailLog,
    Invoice,
    InvoicePayment,
    LocationInvoice,
    LocationInvoicePayment,
    Receipt,
    ServiceEntry,
    Wcc,
)

PAYMENTS = {"INVOICE": (InvoicePayment, "invoice_id"), "LOCATION_INVOICE": (LocationInvoicePayment, "location_invoice_id")}
MODELS = {"INVOICE": Invoice, "LOCATION_INVOICE": LocationInvoice}


def _href(kind, i):
    return {"WCC": f"/wcc/{i}", "PFI": f"/invoices/{i}", "INVOICE": f"/invoices/{i}",
            "LOCATION_INVOICE": f"/location-invoices/{i}", "SE": f"/reconcile?se={i}",
            "RECEIPT": "/receive-payment", "ADVICE": "/payment-advices"}.get(kind, "")


def _step(key, label, done, date=None, ref=None, href=None, note=None):
    return {"key": key, "label": label, "done": bool(done), "date": (str(date)[:10] if date else None),
            "ref": ref, "href": href, "note": note}


def _wcc_sent(wcc_id):
    for log in EmailLog.objects.filter(document_type="WCC", status="SENT").order_by("created_at"):
        if wcc_id in (log.document_ids or []):
            return log.created_at.date().isoformat()
    return None


def _invoice_steps(doc_type, inv) -> list:
    model, fk = PAYMENTS[doc_type]
    pays = list(model.objects.filter(**{fk: inv.id}).order_by("payment_date"))
    receipts = list(Receipt.objects.filter(id__in={p.receipt_id for p in pays if p.receipt_id}))
    advices = pa.for_document(doc_type, inv.id)
    advice_ref = ", ".join(a.internal_id + (f" ({a.client_advice_number})" if a.client_advice_number else "") for a in advices) \
        or (inv.payment_advice_number or None)
    rejected = (inv.rejected_date or "") and not ((inv.resubmitted_date or "") >= (inv.rejected_date or ""))
    return [
        _step("INVOICE", "Invoice", True, inv.invoice_date, inv.invoice_number, _href(doc_type, inv.id)),
        _step("SAP", "Posted to SAP", inv.posted, None, inv.sap_sales_order_number or inv.sap_invoice_number),
        _step("SENT", "Sent", inv.sent_date, inv.sent_date,
              note=f"Rejected {inv.rejected_date[:10]}" if rejected else
              (f"Resubmitted {inv.resubmitted_date[:10]}" if inv.resubmitted_date else None)),
        _step("ADVICE", "Payment advice", bool(advices or inv.payment_advice_number),
              advices[0].advice_date if advices else None, advice_ref, _href("ADVICE", 0) if advices else None),
        _step("RECEIPT", "Receipt knocked off", bool(receipts), receipts[0].received_date if receipts else None,
              ", ".join(r.bank_reference or f"Receipt {r.id}" for r in receipts) or None,
              _href("RECEIPT", 0) if receipts else None),
        _step("PAID", "Paid", inv.paid, pays[-1].payment_date if pays and inv.paid else None,
              note=None if inv.paid or not pays else "Part paid"),
    ]


def _invoice_row(doc_type, inv, se=None):
    return {"documentType": doc_type, "id": inv.id, "number": inv.invoice_number,
            "se": {"id": se.id, "number": se.se_number} if se else None,
            "steps": _invoice_steps(doc_type, inv)}


def _invoices_for_se(se):
    out = []
    for i in se_lib.invoices_by_se([se.se_number]).get(se.se_number, []):
        obj = MODELS[i["documentType"]].objects.filter(id=i["id"]).first()
        if obj:
            out.append(_invoice_row(i["documentType"], obj, se))
    return out


def _origin(se):
    if se.wcc_id:
        w = Wcc.objects.filter(id=se.wcc_id).first()
        if w:
            return {"kind": "WCC", "id": w.id, "number": w.wcc_number, "date": w.created_at.date().isoformat()
                    if w.created_at else None, "sent": _wcc_sent(w.id), "href": _href("WCC", w.id)}
    if se.pfi_id:
        p = Invoice.all_objects.filter(id=se.pfi_id).first()
        if p:
            return {"kind": "PFI", "id": p.id, "number": p.invoice_number, "date": p.invoice_date,
                    "sent": p.sent_date, "href": _href("PFI", p.id)}
    return None


def flow(kind: str, doc_id: int) -> dict:
    """{origin, ses: [{id, number, date, invoices: [row]}], loose: [row]} around one document."""
    kind = kind.upper()
    ses, loose, origin = [], [], None
    if kind in ("WCC", "PFI"):
        if kind == "WCC":
            w = Wcc.objects.filter(id=doc_id).first()
            if w:
                origin = {"kind": "WCC", "id": w.id, "number": w.wcc_number,
                          "date": w.created_at.date().isoformat() if w.created_at else None,
                          "sent": _wcc_sent(w.id), "href": _href("WCC", w.id)}
            ses = list(ServiceEntry.objects.filter(wcc_id=doc_id))
        else:
            p = Invoice.all_objects.filter(id=doc_id).first()
            if p:
                origin = {"kind": "PFI", "id": p.id, "number": p.invoice_number, "date": p.invoice_date,
                          "sent": p.sent_date, "href": _href("PFI", p.id)}
                if not p.is_proforma:  # converted: it is also an invoice
                    loose.append(_invoice_row("INVOICE", p))
            ses = list(ServiceEntry.objects.filter(pfi_id=doc_id))
    elif kind == "SE":
        se = ServiceEntry.objects.filter(id=doc_id).first()
        if se:
            ses, origin = [se], _origin(se)
    elif kind in MODELS:
        obj = (Invoice.all_objects if kind == "INVOICE" else LocationInvoice.objects).filter(id=doc_id).first()
        if obj:
            se = ServiceEntry.objects.filter(se_number=se_lib.norm(obj.se_number)).first() if obj.se_number else None
            if se:
                ses, origin = [se], _origin(se)
            elif kind == "INVOICE" and obj.pfi_value is not None:
                origin = {"kind": "PFI", "id": obj.id, "number": obj.invoice_number, "date": obj.invoice_date,
                          "sent": obj.sent_date, "href": _href("PFI", obj.id)}
                loose.append(_invoice_row(kind, obj))
            else:
                loose.append(_invoice_row(kind, obj))
    se_rows = []
    for se in sorted(ses, key=lambda s: (s.se_date.isoformat() if s.se_date else "9999", s.id)):
        se_rows.append({"id": se.id, "number": se.se_number, "date": se.se_date.isoformat() if se.se_date else None,
                        "href": _href("SE", se.id), "invoices": _invoices_for_se(se)})
    shown = {(r["documentType"], r["id"]) for s in se_rows for r in s["invoices"]}
    loose = [r for r in loose if (r["documentType"], r["id"]) not in shown]
    return {"origin": origin, "ses": se_rows, "loose": loose,
            "stages": ["Origin", "SE", "Invoice", "Posted to SAP", "Sent", "Payment advice", "Receipt knocked off", "Paid"]}
