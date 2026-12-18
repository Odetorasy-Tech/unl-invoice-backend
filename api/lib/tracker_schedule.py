"""
Schedule for one tracker (the client or clients it was uploaded for): an Excel
workbook in the offline tracker's own layout, with five sheets

  Sent WCC, Outstanding WCC, Sent Invoices, Outstanding Invoices, Payment Analysis

Each sheet starts from the rows of the last uploaded tracker and adds what the
app knows that the tracker does not:
  - invoices sent but missing from the tracker
  - invoices the app has as paid move from Outstanding to Payment Analysis
  - WCCs emailed from the app (Sent WCC) and WCCs still waiting for SEs (Outstanding WCC)
A "Source" column says where each row came from. The file can be uploaded again
as the tracker: the header row is recognised the same way.
"""
import io
from collections import Counter
from datetime import date
from decimal import Decimal

from api.lib import reconcile
from api.lib import tracker_import as ti
from api.lib.tracking import _description, invoice_amount_due, today
from api.models import (
    Client,
    DebitNote,
    DebitNotePayment,
    EmailLog,
    Invoice,
    InvoicePayment,
    LocationInvoice,
    LocationInvoicePayment,
    TrackerRow,
    Wcc,
)

ZERO = Decimal(0)
M, D, T, N = "money", "date", "text", "int"

COMMON_HEAD = [("S/N", "sn", N), ("Month of Service", "month", T), ("Type of Service", "serviceType", T),
               ("Customer Name", "customer", T)]
VALUE = [("Value of Work Done (Naira)", "valueNgn", M), ("Value of Work Done (USD)", "valueUsd", M)]
SHEETS = [
    ("Sent WCC", "SENT_WCC", COMMON_HEAD + [
        ("Rig", "rig", T), ("Value of Work Done (Naira)", "valueNgn", M), ("Value of Work Done (USD)", "valueUsd", M),
        ("PFI Number", "pfiNumber", T), ("WCC Submission Date", "submittedDate", D),
        ("PO Received Date", "poReceivedDate", D), ("No of Days", "days", N),
    ]),
    ("Outstanding WCC", "OUT_WCC", COMMON_HEAD + [
        ("Rig", "rig", T), ("Value of Work Done (Naira)", "valueNgn", M), ("Value of Work Done (USD)", "valueUsd", M),
        ("Submission Date", "submittedDate", D),
    ]),
    ("Sent Invoices", "SENT_INV", COMMON_HEAD + VALUE + [("Invoice No", "invoiceNumber", T)]),
    ("Outstanding Invoices", "OUT_INV", COMMON_HEAD + VALUE + [
        ("Invoiced Amount Submitted (Naira)", "invoicedNgn", M), ("Invoiced Amount Submitted (USD)", "invoicedUsd", M),
        ("Invoice Number", "invoiceNumber", T), ("Invoice Submission Date", "submittedDate", D),
        ("Expected Payment Date", "expectedDate", D), ("No of Days", "days", N),
    ]),
    ("Payment Analysis", "PAID", COMMON_HEAD + VALUE + [
        ("Invoiced Amount Submitted (Naira)", "invoicedNgn", M),
        ("Invoiced Amount Submitted (USD)", "invoicedUsd", M), ("Dollar VAT", "vatUsd", M), ("VAT(NGN)", "vatNgn", M),
        ("Dollar WHT", "whtUsd", M), ("WHT(NGN)", "whtNgn", M), ("Dollar NCD", "ncdUsd", M), ("NCD (NGN)", "ncdNgn", M),
        ("Amount Receivable (Naira)", "netNgn", M), ("Amount Receivable (USD)", "netUsd", M),
        ("Submission Date", "submittedDate", D), ("Expected Payment Date", "expectedDate", D),
        ("Invoice No", "invoiceNumber", T), ("Status", "status", T),
        # merged header over 3 columns, like the tracker
        ("Remarks-Payment Advice", "paymentAdvice", T), ("", "paymentDate", D), ("", "paymentNotes", T),
    ]),
]


def _d(v):
    return v if isinstance(v, Decimal) else Decimal(str(v)) if v not in (None, "") else ZERO


def _close(a, b):
    a, b = ti._num(a), ti._num(b)
    return a is not None and b is not None and abs(a - b) <= 1


# ---------------------------------------------------------------- app data


def _docs(client_ids):
    """Every real invoice, location invoice and debit note of these clients, as tracker-shaped dicts."""
    out = []
    for inv in Invoice.objects.filter(client_id__in=client_ids):
        cur = inv.split_currency if inv.is_split and inv.split_currency else inv.currency
        out.append(("INVOICE", inv, cur, invoice_amount_due(inv), inv.vat or ZERO, inv.period, inv.rig_well_name))
    for inv in LocationInvoice.objects.filter(client_id__in=client_ids):
        out.append(("LOCATION_INVOICE", inv, inv.currency, inv.total, inv.vat or ZERO, inv.period, inv.location_name))
    for dn in DebitNote.objects.filter(client_id__in=client_ids):
        iso = ti._date(dn.date)
        month = date.fromisoformat(iso).strftime("%b %Y") if iso else dn.date
        out.append(("DEBIT_NOTE", dn, dn.currency, dn.amount, ZERO, month, ""))
    return out


def _payments(docs):
    """{(type, id): {gross, wht, ncd, net, last, refs}}"""
    spec = {"INVOICE": (InvoicePayment, "invoice_id"), "LOCATION_INVOICE": (LocationInvoicePayment, "location_invoice_id"),
            "DEBIT_NOTE": (DebitNotePayment, "debit_note_id")}
    out = {}
    for t, (model, fk) in spec.items():
        ids = [d[1].id for d in docs if d[0] == t]
        for p in model.objects.filter(**{f"{fk}__in": ids}).order_by("payment_date"):
            a = out.setdefault((t, getattr(p, fk)), {"gross": ZERO, "wht": ZERO, "ncd": ZERO, "net": ZERO, "last": None, "refs": []})
            a["gross"] += _d(p.gross_amount)
            a["wht"] += _d(p.wht_amount)
            a["ncd"] += _d(p.ncd_amount)
            a["net"] += _d(p.net_amount_received)
            a["last"] = p.payment_date
            if p.reference:
                a["refs"].append(p.reference)
    return out


def _number(obj):
    return getattr(obj, "invoice_number", None) or getattr(obj, "debit_note_number", "")


def _days(start, end=None):
    s = ti._date(start)
    if not s:
        return None
    e = ti._date(end) if end else today().isoformat()
    return (date.fromisoformat(e) - date.fromisoformat(s)).days if e else None


def _doc_row(doc, customer, kind, pays):
    t, obj, cur, amount, vat, month, rig = doc
    sfx = "Usd" if cur == "USD" else "Ngn"
    r = {"month": month, "serviceType": _description(t, obj), "customer": customer, "rig": rig,
         "invoiceNumber": _number(obj), "submittedDate": obj.sent_date, "expectedDate": getattr(obj, "due_date", None),
         "_source": "App"}
    r[f"value{sfx}"] = amount - vat
    if kind == "OUT_INV":
        r[f"invoiced{sfx}"] = amount
        r["days"] = _days(obj.sent_date)
    elif kind == "PAID":
        p = pays.get((t, obj.id)) or {}
        r[f"invoiced{sfx}"] = amount
        r[f"vat{sfx}"] = vat
        r[f"wht{sfx}"] = p.get("wht") or None
        r[f"ncd{sfx}"] = p.get("ncd") or None
        r[f"net{sfx}"] = p.get("net") if p else amount
        full = obj.paid or (p and p["gross"] >= amount - Decimal("0.01"))
        r["status"] = "Paid" if full else "Part paid"
        r["paymentAdvice"] = getattr(obj, "payment_advice_number", None) or ""
        r["paymentDate"] = p.get("last") or getattr(obj, "paid_date", None)
        r["paymentNotes"] = "; ".join(p.get("refs") or [])[:300]
    return r


def _wcc_sent_dates(wcc_ids):
    out = {}
    for log in EmailLog.objects.filter(document_type="WCC", status="SENT").order_by("created_at"):
        for i in log.document_ids or []:
            if i in wcc_ids and i not in out:
                out[i] = log.created_at.date().isoformat()
    return out


def _wcc_row(w, customer, sent):
    return {"month": w.created_at.strftime("%b %Y") if w.created_at else "", "serviceType": w.job_description or "",
            "customer": customer, "rig": w.well_name or "", "valueNgn": w.total_ngn or None,
            "valueUsd": w.total_usd or None, "submittedDate": sent, "days": _days(sent) if sent else None,
            "wccNumber": w.wcc_number, "_source": "App"}


# ---------------------------------------------------------------- build


def build(client_ids) -> dict:
    """{sheet kind: [row dict]} for the picked clients."""
    client_ids = sorted({int(i) for i in client_ids})
    key = ti.client_key(client_ids)
    clients = {c.id: c for c in Client.objects.filter(id__in=client_ids)}
    uploaded = list(TrackerRow.objects.filter(client_key=key).order_by("kind", "row_number"))
    by_kind = {}
    for r in uploaded:
        by_kind.setdefault(r.kind, []).append(r)

    # the customer name the tracker itself uses, when it uses one
    names = Counter(r.customer for r in uploaded if r.customer)
    tracker_name = names.most_common(1)[0][0] if names and len(clients) == 1 else None

    def customer(obj):
        c = clients.get(obj.client_id)
        return tracker_name or (c.name if c else "")

    def rows_of(*kinds):
        out = []
        for k in kinds:
            for r in by_kind.get(k, []):
                d = dict(r.data or {})
                d["_source"] = "Tracker"
                d["_numbers"] = [n.strip() for n in r.invoice_numbers.split(",") if n.strip()]
                d["_kind"] = k
                out.append(d)
        return out

    docs = _docs(client_ids)
    pays = _payments(docs)
    doc_by_number = {_number(d[1]).upper(): d for d in docs}
    paid_in_app = {n for n, d in doc_by_number.items() if d[1].paid}  # fully paid
    has_payment = paid_in_app | {n for n, d in doc_by_number.items() if pays.get((d[0], d[1].id))}

    # payment analysis: tracker payment rows + whatever the app has as paid
    paid_rows = [r for r in rows_of("PAID", "BH_PAID", "BH_OUT")
                 if r["_kind"] != "BH_OUT" or ti._is_paid_row("BH_OUT", r)]
    for r in paid_rows:
        if r["_kind"] != "PAID":
            _bh_to_paid(r, doc_by_number)
    in_paid = {n for r in paid_rows for n in r["_numbers"]}
    for n in sorted(has_payment - in_paid):
        paid_rows.append(_doc_row(doc_by_number[n], customer(doc_by_number[n][1]), "PAID", pays))

    # outstanding: tracker rows still unpaid in the app + sent, unpaid documents the tracker lacks
    out_rows = []
    for r in rows_of("OUT_INV", "BH_OUT"):
        if r["_kind"] == "BH_OUT":
            if ti._is_paid_row("BH_OUT", r):
                continue
            _bh_to_out(r, doc_by_number)
        if r["_numbers"] and all(n in paid_in_app for n in r["_numbers"]):
            continue  # paid since: it is on Payment Analysis now
        r["days"] = _days(r.get("submittedDate")) or r.get("days")
        out_rows.append(r)
    in_out = {n for r in out_rows for n in r["_numbers"]} | in_paid
    for n, d in sorted(doc_by_number.items()):
        if d[1].sent_date and n not in paid_in_app and n not in in_out:
            out_rows.append(_doc_row(d, customer(d[1]), "OUT_INV", pays))

    # sent invoices: tracker rows + sent documents not on it (matched by number, or month and value)
    sent_rows = rows_of("SENT_INV")
    sent_numbers = {n for r in sent_rows for n in r["_numbers"]}
    for n, d in sorted(doc_by_number.items(), key=lambda x: (x[1][1].sent_date or "", x[0])):
        if not d[1].sent_date or n in sent_numbers:
            continue
        row = _doc_row(d, customer(d[1]), "SENT_INV", pays)
        val = row.get("valueNgn") if "valueNgn" in row else row.get("valueUsd")
        total = d[3]
        if any(ti._text(r.get("month")).lower() == ti._text(row["month"]).lower()
               and (_close(r.get("valueNgn"), val) or _close(r.get("valueUsd"), val)
                    or _close(r.get("valueNgn"), total) or _close(r.get("valueUsd"), total))
               for r in sent_rows if r["_source"] == "Tracker"):
            continue
        sent_rows.append(row)

    # WCCs
    wccs = list(Wcc.objects.filter(client_id__in=client_ids).order_by("created_at"))
    sent_dates = _wcc_sent_dates({w.id for w in wccs})
    statuses = reconcile.statuses(wccs)

    def on_tracker(rows, w):
        return any((_close(r.get("valueNgn"), w.total_ngn) or not w.total_ngn)
                   and (_close(r.get("valueUsd"), w.total_usd) or not w.total_usd)
                   and (w.total_ngn or w.total_usd)
                   for r in rows if r["_source"] == "Tracker")

    sent_wcc = rows_of("SENT_WCC")
    out_wcc = rows_of("OUT_WCC")
    for w in wccs:
        sent = sent_dates.get(w.id)
        if sent and not on_tracker(sent_wcc, w):
            sent_wcc.append(_wcc_row(w, customer(w), sent))
        if statuses.get(w.id) in ("NO_SE", "SE_UNRECONCILED", "PARTLY_COVERED") and not on_tracker(out_wcc, w):
            out_wcc.append(_wcc_row(w, customer(w), sent))
    for r in sent_wcc:
        if r["_source"] == "Tracker":
            r["days"] = _days(r.get("submittedDate"), r.get("poReceivedDate")) or r.get("days")

    return {"SENT_WCC": sent_wcc, "OUT_WCC": out_wcc, "SENT_INV": sent_rows, "OUT_INV": out_rows, "PAID": paid_rows,
            "_clients": clients}


def _cur_of(r, doc_by_number):
    for n in r.get("_numbers") or []:
        if n in doc_by_number:
            return doc_by_number[n][2]
    return "USD"  # BORR/Helix trackers are mostly dollars


def _bh_to_out(r, doc_by_number):
    sfx = "Usd" if _cur_of(r, doc_by_number) == "USD" else "Ngn"
    r[f"invoiced{sfx}"] = r.get("gross") or r.get("invoiceAmount")


def _bh_to_paid(r, doc_by_number):
    sfx = "Usd" if _cur_of(r, doc_by_number) == "USD" else "Ngn"
    r[f"invoiced{sfx}"] = r.get("gross") or r.get("invoiceAmount")
    r[f"vat{sfx}"] = r.get("vat")
    r[f"wht{sfx}"] = r.get("wht")
    r[f"ncd{sfx}"] = r.get("ncd")
    r[f"net{sfx}"] = r.get("net")
    r["status"] = r.get("status") or "Paid"
    r["paymentNotes"] = " ".join(str(x) for x in (r.get("bank"), r.get("remark")) if x)


def summary(data) -> list:
    return [{"kind": k, "label": label, "rows": len(data[k]),
             "fromApp": sum(1 for r in data[k] if r.get("_source") == "App")} for label, k, _ in SHEETS]


def excel(data) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    head_fill = PatternFill("solid", fgColor="1F3864")
    app_fill = PatternFill("solid", fgColor="E2EFDA")
    bold_white = Font(bold=True, color="FFFFFF")
    for label, kind, cols in SHEETS:
        ws = wb.create_sheet(label)
        cols = cols + [("Source", "_source", T)]
        for c, (h, _, _) in enumerate(cols, start=1):
            cell = ws.cell(row=1, column=c, value=h or None)
            cell.font, cell.fill = bold_white, head_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if kind == "PAID":
            first = next(i for i, c in enumerate(cols, start=1) if c[1] == "paymentAdvice")
            ws.merge_cells(start_row=1, start_column=first, end_row=1, end_column=first + 2)
        ws.row_dimensions[1].height = 32
        rows = data[kind]
        for i, r in enumerate(rows, start=1):
            rr = i + 1
            for c, (_, key, typ) in enumerate(cols, start=1):
                v = i if key == "sn" else r.get(key)
                if typ == D:
                    iso = ti._date(v)
                    v = date.fromisoformat(iso) if iso else (v or None)
                elif typ == M:
                    n = ti._num(v)
                    v = float(n) if n is not None and n != 0 else None
                elif typ == N and key != "sn":
                    n = ti._num(v)
                    v = int(n) if n is not None else None
                elif v is not None and not isinstance(v, (int, float)):
                    v = ti._text(v) or None
                cell = ws.cell(row=rr, column=c, value=v)
                if typ == M:
                    cell.number_format = "#,##0.00"
                elif typ == D and isinstance(v, date):
                    cell.number_format = "DD/MM/YYYY"
                if r.get("_source") == "App":
                    cell.fill = app_fill
        # totals
        tr = len(rows) + 2
        ws.cell(row=tr, column=4, value="Total").font = Font(bold=True)
        for c, (_, _, typ) in enumerate(cols, start=1):
            if typ == M and rows:
                col = get_column_letter(c)
                cell = ws.cell(row=tr, column=c, value=f"=SUM({col}2:{col}{tr - 1})")
                cell.number_format, cell.font = "#,##0.00", Font(bold=True)
        for c, (h, key, typ) in enumerate(cols, start=1):
            width = 6 if key == "sn" else 14 if typ in (M, D) else 12 if typ == N else 28 if key == "serviceType" else 18
            ws.column_dimensions[get_column_letter(c)].width = width
        ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def file_name(clients: dict) -> str:
    codes = "-".join(sorted(c.code for c in clients.values())) or "TRACKER"
    return f"{codes} Schedule {today().strftime('%d-%m-%Y')}.xlsx"

