"""
Schedule for one tracker (the client or clients it was uploaded for): an Excel
workbook in the offline tracker's own layout. Two separate trackers:

  invoice tracker: All Invoices USD, All Invoices NGN, Outstanding Invoices USD, Outstanding Invoices NGN,
                   Payment Analysis USD, Payment Analysis NGN
  WCC tracker:     Outstanding WCC (one sheet per location, or one lump-sum sheet)

Outstanding WCC follows the uploaded tracker: one sheet per location when it had several WCC
sheets, one sheet when it had one. With no uploaded WCC sheet: per location when the WCCs are
at more than one location.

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
    Location,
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
        ("Remarks-Payment Advice", "paymentDate", D), ("", "paymentAdvice", T), ("", "paymentNotes", T),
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
         "_source": "App",
         # BORR/Helix layout
         "invoiceDate": getattr(obj, "invoice_date", None) or getattr(obj, "date", None),
         "currency": cur, "invoiceAmount": amount - vat, "vat": vat or None, "gross": amount}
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
        refs = "; ".join(p.get("refs") or [])[:300]
        r["paymentNotes"] = f"Ref: {refs}" if refs else ""
        r["wht"], r["ncd"], r["net"] = r[f"wht{sfx}"], r[f"ncd{sfx}"], r[f"net{sfx}"]
    return r


def _wcc_sent_dates(wcc_ids):
    out = {}
    for log in EmailLog.objects.filter(document_type="WCC", status="SENT").order_by("created_at"):
        for i in log.document_ids or []:
            if i in wcc_ids and i not in out:
                out[i] = log.created_at.date().isoformat()
    return out


def _wcc_row(w, customer, sent, location=""):
    return {"_location": location,"month": w.created_at.strftime("%b %Y") if w.created_at else "", "serviceType": w.job_description or "",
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
                d["_sheet"] = r.sheet_name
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
        elif r.get("paymentRef") and not r.get("paymentNotes"):
            r["paymentNotes"] = r["paymentRef"]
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
    sent_rows = rows_of("SENT_INV", "BH_ALL")
    for r in sent_rows:
        if r["_kind"] == "BH_ALL":
            _bh_to_sent(r, doc_by_number)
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

    loc_names = dict(Location.objects.filter(id__in={w.location_id for w in wccs if w.location_id})
                     .values_list("id", "name"))
    sent_wcc = rows_of("SENT_WCC")
    out_wcc = rows_of("OUT_WCC")
    for w in wccs:
        sent = sent_dates.get(w.id)
        loc = loc_names.get(w.location_id, "")
        if sent and not on_tracker(sent_wcc, w):
            sent_wcc.append(_wcc_row(w, customer(w), sent, loc))
        if statuses.get(w.id) in ("RAISED_SENT", "PARTIAL_SE") and not on_tracker(out_wcc, w):
            out_wcc.append(_wcc_row(w, customer(w), sent, loc))
    for r in sent_wcc:
        if r["_source"] == "Tracker":
            r["days"] = _days(r.get("submittedDate"), r.get("poReceivedDate")) or r.get("days")

    for rows in (sent_rows, out_rows, paid_rows):
        for r in rows:
            r["_currencies"] = _row_currencies(r, doc_by_number)
    # the "all invoices" list says PAID / UNPAID from the app (or the payment analysis), not from the old tracker
    for r in sent_rows:
        nums = r.get("_numbers") or ([r["invoiceNumber"].upper()] if r.get("invoiceNumber") else [])
        if nums:
            r["_paid"] = all(n in paid_in_app or n in in_paid for n in nums)
    # one sheet per currency only when the client's own tracker does it that way
    split = any((r.data or {}).get("_currency") for r in uploaded if r.kind in ("SENT_INV", "OUT_INV", "PAID"))
    return {"_bh": any(k.startswith("BH_") for k in by_kind), "_split": split, "SENT_WCC": sent_wcc, "OUT_WCC": out_wcc, "SENT_INV": sent_rows, "OUT_INV": out_rows, "PAID": paid_rows,
            "_wcc_groups": wcc_groups(out_wcc, [r for r in uploaded if r.kind == "OUT_WCC"]),
            "_clients": clients}


def _row_currencies(r, doc_by_number) -> list:
    """Which currency sheet(s) a row goes on."""
    for k in ("_currency", "currency"):
        if r.get(k) in ("USD", "NGN"):
            return [r[k]]
    curs = [c for c, sfx in (("USD", "Usd"), ("NGN", "Ngn"))
            if any(ti._num(v) for k, v in r.items() if k.endswith(sfx) and not k.startswith("_"))]
    return curs or [_cur_of(r, doc_by_number)]


BAD_TITLE = str.maketrans({c: " " for c in "[]:*?/\\"})


def _title(t: str) -> str:
    return " ".join(t.translate(BAD_TITLE).split())[:31] or "Sheet"


def wcc_groups(rows, uploaded_rows) -> list:
    """[(sheet title, rows)] for Outstanding WCC: one per location, or one lump sum."""
    tracker_sheets = list(dict.fromkeys(r.sheet_name for r in uploaded_rows))
    locations = {r.get("_location") for r in rows if r.get("_source") == "App" and r.get("_location")}
    per_location = len(tracker_sheets) > 1 or (not tracker_sheets and len(locations) > 1)
    if not per_location:
        title = _title(tracker_sheets[0]) if tracker_sheets else "Outstanding WCC"
        return [(title, rows)]
    groups = {_title(t): [] for t in tracker_sheets}
    for r in rows:
        if r.get("_source") == "Tracker" and r.get("_sheet"):
            groups.setdefault(_title(r["_sheet"]), []).append(r)
            continue
        loc = (r.get("_location") or "").strip()
        # the tracker's own sheet for this location, when its name has the location in it
        title = next((t for t in groups if loc and ti._norm(loc) in ti._norm(t)), None)
        title = title or _title(f"Outstanding WCC - {loc}" if loc else "Outstanding WCC - No location")
        groups.setdefault(title, []).append(r)
    return list(groups.items())


def _cur_of(r, doc_by_number):
    for n in r.get("_numbers") or []:
        if n in doc_by_number:
            return doc_by_number[n][2]
    return "USD"  # BORR/Helix trackers are mostly dollars


def _bh_to_sent(r, doc_by_number):
    sfx = "Usd" if _cur_of(r, doc_by_number) == "USD" else "Ngn"
    r[f"value{sfx}"] = r.get("invoiceAmount")
    iso = ti._date(r.get("invoiceDate"))
    r["month"] = r.get("month") or (date.fromisoformat(iso).strftime("%b %Y") if iso else "")


# BORR/Helix layout: the same columns on every sheet
def bh_cols(cur):
    return [
        ("S/N", "sn", N), ("Name", "customer", T), ("Service Description", "serviceType", T),
        ("Invoice Number", "invoiceNumber", T), ("Invoice Date", "invoiceDate", D),
        (f"Invoice Amount ({cur})", "invoiceAmount", M), ("Mark Up", "markup", M), (f"7.5% Vat ({cur})", "vat", M),
        (f"Gross Amount ({cur})", "gross", M), ("Submission Date", "submittedDate", D), ("Payment Date", "expectedDate", D),
        ("No of Days", "days", N), ("WHT Deducted", "wht", M), ("NCD", "ncd", M), ("Net Amount Receivable", "net", M),
        ("Payment Date", "paymentDate", D), ("Bank", "bank", T), ("Remark", "remark", T),
    ]


def _bh_rows(rows, role):
    """Copies with the Remark column the BORR way."""
    out = []
    for r in rows:
        r = dict(r)
        if role == "ALL":
            if "_paid" in r:
                r["remark"] = "PAID" if r["_paid"] else "UNPAID"
        elif role == "OUT":
            r["remark"] = "UNPAID"
        else:
            r["remark"] = r.get("paymentRef") or r.get("paymentAdvice") or r.get("remark") or ""
        out.append(r)
    return out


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


SHEET_BY_KIND = {k: (label, cols) for label, k, cols in SHEETS}
CUR_SFX = {"USD": "Usd", "NGN": "Ngn"}


def _cols_for(cols, cur):
    """Only this currency's money columns (keys ending in Usd / Ngn)."""
    other = "Ngn" if cur == "USD" else "Usd"
    return [c for c in cols if not c[1].endswith(other)]


def layout(data, tracker_type="INVOICES") -> list:
    """[(sheet title, kind, columns, rows)] in the tracker's order, for one tracker type
    (FULL = the invoice tracker's sheets, then the WCC tracker's)."""
    if tracker_type == "FULL":
        return layout(data, "INVOICES") + layout(data, "WCC")
    out = []
    if tracker_type == "WCC":
        out.append(("Sent WCC", "SENT_WCC", SHEET_BY_KIND["SENT_WCC"][1], data["SENT_WCC"]))
        for title, rows in data.get("_wcc_groups") or [("Outstanding WCC", data["OUT_WCC"])]:
            out.append((title, "OUT_WCC", SHEET_BY_KIND["OUT_WCC"][1], rows))
        return out
    if not data.get("_split") and not data.get("_bh"):
        # both currencies side by side on each sheet, like most clients' trackers
        for kind, title in (("SENT_INV", "Sent Invoices"), ("OUT_INV", "Outstanding Invoices"),
                            ("PAID", "Payment Analysis")):
            out.append((title, kind, SHEET_BY_KIND[kind][1], data[kind]))
        return out
    if data.get("_bh"):
        # BORR/Helix: their own columns; same sheet names as everyone else
        for kind, label, role, out_kind in (("SENT_INV", "All Invoices", "ALL", "BH_ALL"),
                                            ("OUT_INV", "Outstanding Invoices", "OUT", "BH_OUT"),
                                            ("PAID", "Payment Analysis", "PAID", "BH_PAID")):
            for cur in ("USD", "NGN"):
                rows = [r for r in data[kind] if cur in r.get("_currencies", [cur])]
                out.append((f"{label} {cur}", out_kind, bh_cols(cur), _bh_rows(rows, role)))
        return out
    for kind, label in (("SENT_INV", "All Invoices"), ("OUT_INV", "Outstanding Invoices")):
        for cur in ("USD", "NGN"):
            out.append((f"{label} {cur}", kind, _cols_for(SHEET_BY_KIND[kind][1], cur),
                        [r for r in data[kind] if cur in r.get("_currencies", [cur])]))
    for cur in ("USD", "NGN"):
        out.append((f"Payment Analysis {cur}", "PAID", _cols_for(SHEET_BY_KIND["PAID"][1], cur),
                    [r for r in data["PAID"] if cur in r.get("_currencies", [cur])]))
    return out


def summary(data, tracker_type="INVOICES") -> list:
    return [{"kind": kind, "label": title, "rows": len(rows),
             "fromApp": sum(1 for r in rows if r.get("_source") == "App")} for title, kind, _, rows in layout(data, tracker_type)]


def excel(data, tracker_type="INVOICES") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    head_fill = PatternFill("solid", fgColor="1F3864")
    app_fill = PatternFill("solid", fgColor="E2EFDA")
    bold_white = Font(bold=True, color="FFFFFF")
    for label, kind, cols, rows in layout(data, tracker_type):
        ws = wb.create_sheet(label)
        cols = cols + [("Source", "_source", T)]
        for c, (h, _, _) in enumerate(cols, start=1):
            cell = ws.cell(row=1, column=c, value=h or None)
            cell.font, cell.fill = bold_white, head_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if kind == "PAID":
            first = next(i for i, c in enumerate(cols, start=1) if c[1] == "paymentDate")
            ws.merge_cells(start_row=1, start_column=first, end_row=1, end_column=first + 2)
        ws.row_dimensions[1].height = 32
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
        label_col = next((i for i, c in enumerate(cols, start=1) if c[1] == "customer"), 4)
        ws.cell(row=tr, column=label_col, value="Total").font = Font(bold=True)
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


def file_name(clients: dict, tracker_type="INVOICES") -> str:
    codes = "-".join(sorted(c.code for c in clients.values())) or "TRACKER"
    what = {"WCC": "WCC Schedule", "FULL": "Full Tracker"}.get(tracker_type, "Invoice Schedule")
    return f"{codes} {what} {today().strftime('%d-%m-%Y')}.xlsx"

