"""
Download reports:

  trade_receivables(as_at, client_id)   what every client owed on a given date, by age band
                                        (invoices, location invoices, debit notes dated on or before it,
                                        less payments dated on or before it)
  se_report(location_id, client_id)     every SE: what it was issued against, its value, invoiced value,
                                        cover, excess and where the excess went
  location_report(location_id, as_at)   one location: its WCCs, its location invoices (owed as at the
                                        date) and its SEs
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from api.lib import reconcile
from api.lib import service_entries as se_lib
from api.lib.tracking import _bucket, _description, invoice_amount_due
from api.lib.xlsx_report import build_workbook
from api.models import (
    Client,
    DebitNote,
    DebitNotePayment,
    Invoice,
    InvoicePayment,
    Location,
    LocationInvoice,
    LocationInvoicePayment,
    ServiceEntry,
    Wcc,
)

ZERO = Decimal(0)
BUCKETS = ["Not due", "1-30 days", "31-60 days", "61-90 days", "Over 90 days", "No due date"]


def _iso(v):
    s = str(v or "")[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _paid_by(model, fk, ids, as_at):
    out = defaultdict(lambda: ZERO)
    for p in model.objects.filter(**{f"{fk}__in": ids}):
        d = _iso(p.payment_date)
        if d and d <= as_at:
            out[getattr(p, fk)] += Decimal(str(p.gross_amount or 0))
    return out


# ---------------------------------------------------------------- trade receivables at a date


def receivable_rows(as_at: date, client_id=None, location_id=None) -> list:
    clients = {c.id: c for c in Client.objects.all()}
    docs = []
    inv = Invoice.objects.all()
    loc = LocationInvoice.objects.all()
    dn = DebitNote.objects.all()
    if client_id:
        inv, loc, dn = inv.filter(client_id=client_id), loc.filter(client_id=client_id), dn.filter(client_id=client_id)
    if location_id:
        inv, dn = inv.none(), dn.none()
        loc = loc.filter(location_id=location_id)
    for i in inv:
        cur = i.split_currency if i.is_split and i.split_currency else i.currency
        docs.append(("INVOICE", i, cur, invoice_amount_due(i), i.invoice_date))
    for i in loc:
        docs.append(("LOCATION_INVOICE", i, i.currency, Decimal(str(i.total)), i.invoice_date))
    for d in dn:
        docs.append(("DEBIT_NOTE", d, d.currency, Decimal(str(d.amount)), d.date))
    docs = [x for x in docs if (_iso(x[4]) or date.max) <= as_at]
    paid = {
        "INVOICE": _paid_by(InvoicePayment, "invoice_id", [x[1].id for x in docs if x[0] == "INVOICE"], as_at),
        "LOCATION_INVOICE": _paid_by(LocationInvoicePayment, "location_invoice_id",
                                     [x[1].id for x in docs if x[0] == "LOCATION_INVOICE"], as_at),
        "DEBIT_NOTE": _paid_by(DebitNotePayment, "debit_note_id", [x[1].id for x in docs if x[0] == "DEBIT_NOTE"], as_at),
    }
    rows = []
    for doc_type, obj, cur, amount, doc_date in docs:
        received = paid[doc_type].get(obj.id, ZERO)
        outstanding = Decimal(str(amount)) - received
        if outstanding <= Decimal("0.01"):
            continue
        due = _iso(getattr(obj, "due_date", None))
        days = (as_at - due).days if due else None
        c = clients.get(obj.client_id)
        rows.append({
            "clientCode": c.code if c else "", "clientName": c.name if c else "",
            "documentType": {"INVOICE": "Invoice", "LOCATION_INVOICE": "Location invoice", "DEBIT_NOTE": "Debit note"}[doc_type],
            "number": getattr(obj, "invoice_number", None) or getattr(obj, "debit_note_number", ""),
            "date": str(doc_date)[:10], "description": _description(doc_type, obj),
            "location": getattr(obj, "location_name", "") or "",
            "currency": cur, "amount": float(amount), "received": float(received), "outstanding": float(outstanding),
            "sentDate": (obj.sent_date or "")[:10] or None, "dueDate": due.isoformat() if due else None,
            "daysOverdue": max(days, 0) if days is not None else None, "ageBand": _bucket(days),
        })
    rows.sort(key=lambda r: (r["clientCode"], r["currency"], r["date"], r["number"]))
    return rows


def receivable_summary(rows) -> list:
    acc = {}
    for r in rows:
        k = (r["clientCode"], r["clientName"], r["currency"])
        a = acc.setdefault(k, {"clientCode": k[0], "clientName": k[1], "currency": k[2], **{b: 0.0 for b in BUCKETS},
                               "total": 0.0})
        a[r["ageBand"]] += r["outstanding"]
        a["total"] += r["outstanding"]
    out = sorted(acc.values(), key=lambda a: (a["currency"], -a["total"]))
    for cur in sorted({a["currency"] for a in out}):
        part = [a for a in out if a["currency"] == cur]
        out.append({"clientName": f"TOTAL {cur}", "currency": cur, "_bold": True,
                    **{b: sum(a[b] for a in part) for b in BUCKETS}, "total": sum(a["total"] for a in part)})
    return out


SUMMARY_COLUMNS = [("clientCode", "Client", 12), ("clientName", "Client name", 30), ("currency", "Currency", 9),
                   *[(b, b, 15) for b in BUCKETS], ("total", "Total owed", 16)]
DETAIL_COLUMNS = [("clientCode", "Client", 10), ("documentType", "Type", 15), ("number", "Number", 20),
                  ("date", "Date", 12), ("description", "Description", 40), ("location", "Location", 18),
                  ("currency", "Currency", 9), ("amount", "Amount", 16), ("received", "Received by the date", 16),
                  ("outstanding", "Owed", 16), ("sentDate", "Sent", 12), ("dueDate", "Due", 12),
                  ("daysOverdue", "Days overdue", 10), ("ageBand", "Age band", 14)]


def trade_receivables_xlsx(as_at: date, client_id=None) -> bytes:
    rows = receivable_rows(as_at, client_id)
    title = f"Trade receivables as at {as_at:%d %b %Y}"
    return build_workbook([
        ("By client", title, SUMMARY_COLUMNS, receivable_summary(rows), (*BUCKETS, "total")),
        ("Invoices", f"{title} - documents", DETAIL_COLUMNS, rows, ("amount", "received", "outstanding")),
    ])


# ---------------------------------------------------------------- SE report


def se_rows(location_id=None, client_id=None) -> list:
    wccs = Wcc.objects.all()
    if location_id:
        wccs = wccs.filter(location_id=location_id)
    if client_id:
        wccs = wccs.filter(client_id=client_id)
    docs = reconcile.wcc_docs(wccs)
    if not location_id:
        docs += reconcile.pfi_docs(client_id)
    views = reconcile.compute(docs)
    locations = dict(Location.objects.values_list("id", "name"))
    clients = {c.id: c for c in Client.objects.all()}
    rows = []
    for d in docs:
        v = views[(d.kind, d.id)]
        loc = locations.get(getattr(d.obj, "location_id", None), "")
        for s in v["ses"]:
            c = clients.get(d.client_id)
            rows.append({
                "seNumber": s["seNumber"], "clientCode": c.code if c else "", "issuedAgainst": d.kind,
                "docNumber": d.number, "docLabel": doc_label(d), "location": loc, "received": s["received"], "invoicedOn": s["invoicedOn"],
                "invoices": ", ".join(i["invoiceNumber"] for i in s["invoices"]),
                **{f"{k}{cur}": s[k][cur] for k in ("value", "invoicedValue", "allocated", "excess", "excessUsed",
                                                     "excessAvailable") for cur in ("USD", "NGN")},
                "docStatus": v["statusLabel"],
            })
    if not location_id:  # SEs not linked to a WCC or PFI yet
        loose = ServiceEntry.objects.filter(wcc_id__isnull=True, pfi_id__isnull=True)
        if client_id:
            loose = loose.filter(client_id=client_id)
        invs = se_lib.invoices_by_se([s.se_number for s in loose])
        for s in loose:
            c = clients.get(s.client_id)
            rows.append({"seNumber": s.se_number, "clientCode": c.code if c else "", "issuedAgainst": "Not linked",
                         "received": s.se_date.isoformat() if s.se_date else None,
                         "invoices": ", ".join(i["invoiceNumber"] for i in invs.get(s.se_number, [])),
                         "docStatus": "Link it to its WCC or PFI"})
    rows.sort(key=lambda r: (r.get("clientCode") or "", r.get("issuedAgainst") == "Not linked",
                             r.get("docLabel") or "", r.get("docNumber") or "", r["seNumber"]))
    for r in rows:
        if r.get("issuedAgainst") == "Not linked":
            r["docLabel"] = "SEs not linked to a WCC or PFI yet"
    return rows


def doc_label(d) -> str:
    """How a document is named in reports. Clients don't use our internal WCC numbers, so a WCC is
    named by its job description; a PFI by its number (the client has the pro forma)."""
    if d.kind == "WCC":
        return (d.title or "").strip() or "WCC (no job description)"
    return f"PFI {d.number}" + (f" - {d.title}" if d.title else "")


def grouped(rows, label_key="docLabel", heading=None) -> list:
    """Rows under a bold heading per document (rows arrive sorted by document)."""
    out, last = [], object()
    for r in rows:
        label = r.get(label_key)
        if label != last:
            last = label
            if label:
                out.append({"_group": heading(r) if heading else label})
        out.append(r)
    return out


def _se_heading(r) -> str:
    if r.get("issuedAgainst") == "WCC":
        return f"WCC: {r['docLabel']}" + (f"   ({r['location']})" if r.get("location") else "")
    return r["docLabel"]


SE_MONEY = [f"{k}{c}" for k in ("value", "invoicedValue", "allocated", "excess", "excessUsed", "excessAvailable")
            for c in ("USD", "NGN")]
SE_COLUMNS = [("seNumber", "SE", 14), ("clientCode", "Client", 10), ("issuedAgainst", "Issued against", 11),
              ("location", "Location", 18), ("received", "SE date", 12),
              ("invoicedOn", "Invoiced", 12), ("invoices", "Invoices", 26),
              ("valueUSD", "SE value USD", 15), ("valueNGN", "SE value NGN", 17),
              ("invoicedValueUSD", "Invoiced USD", 15), ("invoicedValueNGN", "Invoiced NGN", 17),
              ("allocatedUSD", "Covers its own USD", 15), ("allocatedNGN", "Covers its own NGN", 17),
              ("excessUSD", "Excess USD", 14), ("excessNGN", "Excess NGN", 16),
              ("excessUsedUSD", "Excess used USD", 14), ("excessUsedNGN", "Excess used NGN", 16),
              ("excessAvailableUSD", "Excess left USD", 14), ("excessAvailableNGN", "Excess left NGN", 16),
              ("docStatus", "WCC / PFI status", 20)]


def se_report_xlsx(location_id=None, client_id=None) -> bytes:
    loc = Location.objects.filter(id=location_id).first() if location_id else None
    title = f"SE report - {loc.name if loc else 'all locations'}"
    return build_workbook([("SEs", title, SE_COLUMNS, grouped(se_rows(location_id, client_id), heading=_se_heading), SE_MONEY)])


# ---------------------------------------------------------------- location report


WCC_COLUMNS = [("description", "WCC (job description)", 44), ("date", "Date", 12),
               ("valueUSD", "Value USD", 15), ("valueNGN", "Value NGN", 17),
               ("outstandingUSD", "Still to cover USD", 15), ("outstandingNGN", "Still to cover NGN", 17),
               ("status", "Status", 20)]


def location_report_xlsx(location_id: int, as_at: date) -> bytes:
    loc = Location.objects.filter(id=location_id).first()
    name = loc.name if loc else f"Location {location_id}"
    wccs = list(Wcc.objects.filter(location_id=location_id).order_by("created_at"))
    views = reconcile.compute(reconcile.wcc_docs(wccs))
    wcc_rows = []
    for w in wccs:
        v = views[("WCC", w.id)]
        wcc_rows.append({"wccNumber": w.wcc_number, "date": w.created_at.date().isoformat() if w.created_at else None,
                         "description": reconcile.wcc_title(w) or w.well_name or "WCC (no job description)",
                         "valueUSD": v["originalValue"]["USD"], "valueNGN": v["originalValue"]["NGN"],
                         "outstandingUSD": v["outstanding"]["USD"], "outstandingNGN": v["outstanding"]["NGN"],
                         "status": v["statusLabel"]})
    inv_rows = receivable_rows(as_at, location_id=location_id)
    all_inv = []
    paid_by = _paid_by(LocationInvoicePayment, "location_invoice_id",
                       list(LocationInvoice.objects.filter(location_id=location_id).values_list("id", flat=True)), as_at)
    for i in LocationInvoice.objects.filter(location_id=location_id).order_by("invoice_date"):
        if (_iso(i.invoice_date) or date.max) > as_at:
            continue
        received = paid_by.get(i.id, ZERO)
        all_inv.append({"number": i.invoice_number, "period": i.period, "date": str(i.invoice_date)[:10],
                        "kind": "Catering" if i.kind == "CATERING" else "Rig rate", "currency": i.currency,
                        "amount": float(i.total), "received": float(received),
                        "outstanding": float(Decimal(str(i.total)) - received), "seNumber": i.se_number or "",
                        "sentDate": (i.sent_date or "")[:10] or None, "posted": "Yes" if i.posted else "No"})
    inv_columns = [("number", "Invoice", 20), ("period", "Period", 14), ("date", "Date", 12), ("kind", "Kind", 10),
                   ("seNumber", "SE", 14), ("currency", "Currency", 9), ("amount", "Amount", 16),
                   ("received", "Received by the date", 16), ("outstanding", "Owed", 16), ("sentDate", "Sent", 12),
                   ("posted", "In SAP", 8)]
    title = f"{name} as at {as_at:%d %b %Y}"
    return build_workbook([
        ("WCCs", f"{title} - WCCs", WCC_COLUMNS, wcc_rows, ("valueUSD", "valueNGN", "outstandingUSD", "outstandingNGN")),
        ("Location invoices", f"{title} - location invoices", inv_columns, all_inv, ("amount", "received", "outstanding")),
        ("Owed", f"{title} - owed, by age", DETAIL_COLUMNS, inv_rows, ("amount", "received", "outstanding")),
        ("SEs", f"{title} - SEs", SE_COLUMNS, grouped(se_rows(location_id), heading=_se_heading), SE_MONEY),
    ])
