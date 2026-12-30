"""Search any number from anywhere (Ctrl+K): invoices, pro formas, location invoices, debit notes, WCCs,
SEs, payment advices and clients, by their own number or the PO, SE and SAP numbers they carry."""
from django.db.models import Q
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.models import Client, DebitNote, Invoice, LocationInvoice, PaymentAdvice, ServiceEntry, Wcc

LIMIT = 8


def _hit(kind, label, obj_id, number, sub, link, matched=""):
    return {"kind": kind, "group": label, "id": obj_id, "number": number, "sub": sub, "link": link, "matched": matched}


def _matched(q, pairs):
    """Which field the text was found in, when it is not the document's own number."""
    ql = q.lower()
    for name, value in pairs:
        if value and ql in str(value).lower():
            return f"{name} {value}"
    return ""


@api_view(["GET"])
def search(request):
    q = (request.query_params.get("q") or "").strip()
    if len(q) < 2:
        return Response({"q": q, "results": []})
    clients = {c.id: c for c in Client.objects.all()}
    name = lambda cid: getattr(clients.get(cid), "code", "") or ""  # noqa: E731
    out = []

    inv_q = (Q(invoice_number__icontains=q) | Q(po_number__icontains=q) | Q(se_number__icontains=q)
             | Q(sap_sales_order_number__icontains=q) | Q(sap_invoice_number__icontains=q)
             | Q(non_po_ref_no__icontains=q) | Q(payment_advice_number__icontains=q))
    for inv in Invoice.all_objects.filter(inv_q).order_by("-id")[:LIMIT * 2]:
        pfi = inv.is_proforma
        m = _matched(q, [("PO", inv.po_number), ("SE", inv.se_number), ("SAP order", inv.sap_sales_order_number),
                         ("SAP invoice", inv.sap_invoice_number), ("Advice", inv.payment_advice_number)]) \
            if q.lower() not in inv.invoice_number.lower() else ""
        out.append(_hit("PFI" if pfi else "INVOICE", "Pro formas" if pfi else "Invoices", inv.id, inv.invoice_number,
                        f"{name(inv.client_id)} · {inv.period or inv.invoice_date} · {inv.currency} {float(inv.total):,.2f}",
                        f"/invoices/{inv.id}", m))

    loc_q = (Q(invoice_number__icontains=q) | Q(po_number__icontains=q) | Q(se_number__icontains=q)
             | Q(sap_sales_order_number__icontains=q) | Q(sap_invoice_number__icontains=q))
    for inv in LocationInvoice.objects.filter(loc_q).order_by("-id")[:LIMIT]:
        m = _matched(q, [("PO", inv.po_number), ("SE", inv.se_number), ("SAP order", inv.sap_sales_order_number),
                         ("SAP invoice", inv.sap_invoice_number)]) if q.lower() not in inv.invoice_number.lower() else ""
        out.append(_hit("LOCATION_INVOICE", "Location invoices", inv.id, inv.invoice_number,
                        f"{name(inv.client_id)} · {inv.location_name} · {inv.period}", f"/location-invoices/{inv.id}", m))

    for dn in DebitNote.objects.filter(debit_note_number__icontains=q).order_by("-id")[:LIMIT]:
        out.append(_hit("DEBIT_NOTE", "Debit notes", dn.id, dn.debit_note_number,
                        f"{name(dn.client_id)} · {dn.date} · {dn.currency} {float(dn.amount):,.2f}", f"/debit-notes/{dn.id}"))

    for w in Wcc.objects.filter(Q(wcc_number__icontains=q) | Q(po_number__icontains=q)
                                | Q(service_entry_number__icontains=q)).order_by("-id")[:LIMIT]:
        m = _matched(q, [("PO", w.po_number), ("SE", w.service_entry_number)]) if q.lower() not in w.wcc_number.lower() else ""
        out.append(_hit("WCC", "WCCs", w.id, w.wcc_number,
                        f"{name(w.client_id)} · {w.job_description or w.well_name or ''}"[:120], f"/wcc/{w.id}", m))

    for se in ServiceEntry.objects.filter(Q(se_number__icontains=q) | Q(po_number__icontains=q)).order_by("-id")[:LIMIT]:
        m = _matched(q, [("PO", se.po_number)]) if q.lower() not in se.se_number.lower() else ""
        out.append(_hit("SE", "Service entries", se.id, se.se_number, f"{name(se.client_id)} · PO {se.po_number or '-'}",
                        f"/reconcile?se={se.se_number}", m))

    for a in PaymentAdvice.objects.filter(Q(internal_id__icontains=q) | Q(client_advice_number__icontains=q)).order_by("-id")[:LIMIT]:
        out.append(_hit("ADVICE", "Payment advices", a.id, a.client_advice_number or a.internal_id,
                        f"{name(a.client_id)} · {a.internal_id}" + (f" · {a.advice_date}" if a.advice_date else ""),
                        f"/payment-advices?q={a.internal_id}"))

    ql = q.lower()
    for c in clients.values():
        if ql in (c.code or "").lower() or ql in (c.name or "").lower():
            out.append(_hit("CLIENT", "Clients", c.id, c.code, c.name, f"/invoices?f.client={c.id}"))
            if sum(1 for h in out if h["kind"] == "CLIENT") >= LIMIT:
                break

    # exact number matches first, then by group
    exact = [h for h in out if h["number"].lower() == ql]
    rest = [h for h in out if h["number"].lower() != ql]
    return Response({"q": q, "results": (exact + rest)[:60]})
