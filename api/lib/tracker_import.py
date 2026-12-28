"""
Offline tracker upload.

The supervisor's Excel trackers have these sheets (recognised by their header
row, whatever the sheet is called):

  OUT_INV   Outstanding invoices     invoice no, submission date, expected payment date
  SENT_INV  Sent invoices            month, type, customer, value (no invoice number)
  OUT_WCC   Outstanding WCC          month, customer, rig, value, submission date
  SENT_WCC  Sent WCC                 + PFI number, WCC submission date, PO received date
  PAID      Payment analysis         invoice no, VAT/WHT/NCD, amount receivable, status
  BH_OUT    BORR/Helix outstanding   invoice no, invoice/submission/payment dates, WHT, NCD, net, bank
  BH_PAID   BORR/Helix payment       invoice no, WHT, net, payment date, bank
  BH_ALL    BORR/Helix all invoices  same columns as BH_OUT; a list only: it never marks anything paid or unpaid

BORR/Helix sheets are told apart from other layouts by their headers, and from each other by
the sheet name (payment analysis / outstanding / anything else = all invoices). A sheet whose
name says nothing defaults to "all invoices", the kind that changes nothing.

Every row is kept (TrackerRow) so the offline tracker can be seen next to the
app. Rows with an invoice number also update the app:
  - submission date -> invoice sent date (only if the app has none)
  - expected payment date -> due date (only if the app has none)
  - a row on a payment sheet -> one payment recorded and the invoice marked paid
    (only if the invoice has no payment yet, so re-uploading is safe)
"""
import io
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from api.models import (
    DebitNote,
    DebitNotePayment,
    Invoice,
    InvoicePayment,
    LocationInvoice,
    LocationInvoicePayment,
    Receipt,
    TrackerImport,
    TrackerRow,
)


ZERO = Decimal(0)


def _norm(h) -> str:
    return re.sub(r"[^a-z0-9%]+", " ", str(h or "").lower()).strip()


# header text (normalised) -> field, per sheet kind. Duplicated headers ("Payment Date" twice)
# are numbered in order: "payment date", "payment date 2".
COMMON = {
    "s n": "sn", "s no": "sn",
    "month of service": "month",
    "type of service": "serviceType", "month of service +1": "serviceType",
    "customer name": "customer", "name": "customer",
    "value of work done naira": "valueNgn",
    "value of work done usd": "valueUsd",
    "rig": "rig",
}
SPECS = {
    "PAID": {
        "invoiced amount submitted naira": "invoicedNgn", "invoiced amount submitted usd": "invoicedUsd",
        "dollar vat": "vatUsd", "vat ngn": "vatNgn", "dollar wht": "whtUsd", "wht ngn": "whtNgn",
        "dollar ncd": "ncdUsd", "ncd ngn": "ncdNgn",
        "amount receivable naira": "netNgn", "amount receivable usd": "netUsd",
        "submission date": "submittedDate", "expected payment date": "expectedDate",
        "invoice no": "invoiceNumber", "status": "status",
        # merged over 3 columns: payment advice number(s), payment date, notes
        "remarks payment advice": "paRemark1", "remarks payment advice +1": "paRemark2",
        "remarks payment advice +2": "paRemark3", "remarks payment advice +3": "paRemark4",
        "remarks payment advice +4": "paRemark5",
    },
    "OUT_INV": {
        "invoiced amount submitted naira": "invoicedNgn", "invoiced amount submitted usd": "invoicedUsd",
        "invoice number": "invoiceNumber", "invoice submission date": "submittedDate",
        "expected payment date": "expectedDate", "no of days": "days",
    },
    "SENT_WCC": {
        "pfi number": "pfiNumber", "wcc submission date": "submittedDate",
        "po recieved date": "poReceivedDate", "po received date": "poReceivedDate", "no of days": "days",
    },
    "OUT_WCC": {"submission date": "submittedDate"},
    "BH_OUT": {
        "service description": "serviceType", "invoice number": "invoiceNumber", "invoice date": "invoiceDate",
        "invoice amount ngn": "invoiceAmount", "invoice amount usd": "invoiceAmount", "mark up": "markup",
        "7 5% vat ngn": "vat", "7 5% vat usd": "vat", "gross amount ngn": "gross", "gross amount usd": "gross",
        "submission date": "submittedDate", "payment date": "expectedDate", "no of days": "days",
        "wht deducted": "wht", "ncd": "ncd", "net amount receivable": "net", "payment date 2": "paymentDate",
        "bank": "bank", "remark": "remark", "aging": "aging",
    },
    "BH_ALL": {},  # filled in below: same columns as BH_OUT
    "BH_PAID": {
        "service description": "serviceType", "invoice number": "invoiceNumber", "invoice date": "invoiceDate",
        "invoice amount usd": "invoiceAmount", "invoice amount ngn": "invoiceAmount",
        "mark up 10%": "markup", "mark up": "markup", "7 5% vat usd": "vat", "7 5% vat ngn": "vat",
        "gross amount usd": "gross", "gross amount ngn": "gross", "submission date": "submittedDate",
        "payment date": "expectedDate", "no of days": "days", "wht deducted 5%": "wht", "wht deducted": "wht",
        "net amount receivable": "net", "payment date 2": "paymentDate", "aging days": "aging", "bank": "bank",
    },
    "SENT_INV": {"invoice no": "invoiceNumber", "invoice number": "invoiceNumber"},
}
SPECS["BH_ALL"] = dict(SPECS["BH_OUT"])
SPECS["BH_PAID"]["remark"] = "remark"
SPECS["BH_OUT"]["aging days"] = "aging"
SPECS["BH_ALL"]["aging days"] = "aging"
# how each kind is recognised: all of these (normalised) headers must be present
SIGNATURES = [
    ("PAID", {"amount receivable naira", "invoice no"}),
    ("BH_PAID", {"net amount receivable", "aging days"}),
    ("BH_OUT", {"net amount receivable", "invoice number", "remark"}),
    ("OUT_INV", {"invoice number", "expected payment date", "customer name"}),
    ("SENT_WCC", {"pfi number"}),
    ("OUT_WCC", {"rig", "submission date", "customer name"}),
    ("SENT_INV", {"month of service", "customer name", "value of work done naira"}),
]
KIND_LABELS = {
    "OUT_INV": "Outstanding invoices",
    "SENT_INV": "All invoices",
    "OUT_WCC": "Outstanding WCC",
    "SENT_WCC": "Sent WCC",
    "PAID": "Payment analysis",
    "BH_OUT": "BORR/Helix outstanding",
    "BH_PAID": "BORR/Helix payment analysis",
    "BH_ALL": "BORR/Helix all invoices",
}
PAYMENT_KINDS = {"PAID", "BH_PAID"}

# the two trackers are uploaded and downloaded separately
TRACKER_TYPES = {
    "INVOICES": {"SENT_INV", "OUT_INV", "PAID", "BH_OUT", "BH_PAID", "BH_ALL"},
    "WCC": {"OUT_WCC", "SENT_WCC"},
}
TRACKER_TYPE_LABELS = {"INVOICES": "invoice tracker", "WCC": "WCC tracker"}


def _headers(cells):
    """
    Normalised headers. A repeated header gets a number ("payment date 2"). Blank cells right
    after a header get that header plus " +1", " +2" (a merged header such as
    "Remarks-Payment Advice" spanning 3 columns only has text in its first cell).
    """
    seen, out = {}, []
    last, extra = "", 0
    for c in cells:
        n = _norm(c)
        if n:
            seen[n] = seen.get(n, 0) + 1
            if seen[n] > 1:
                n = f"{n} {seen[n]}"
            last, extra = n, 0
        elif last:
            extra += 1
            n = f"{last} +{extra}"
        out.append(n)
    return out


def _bh_payment_ref(headers, cells, r):
    """BORR payment analysis: the remarks area (several unnamed columns) holds the batch total and a
    posting reference like "POSTED-SAP-1432". Keeps the reference text; never treats it as a payment advice."""
    start = next((i for i, h in enumerate(headers) if h.startswith(("remaks", "remarks", "remark"))), None)
    if start is None:
        return
    for v in cells[start:]:
        if isinstance(v, str) and v.strip() and v.strip() != "**":
            r["paymentRef"] = v.strip()[:200]
            r.pop("remark", None)
            return


CUR_WORDS = re.compile(r"\b(naira|ngn|usd|dollars?)\b")


def _bare(h: str) -> str:
    """Header without its currency word: "value of work done naira" -> "value of work done"."""
    return re.sub(r"\s+", " ", CUR_WORDS.sub(" ", h)).strip()


def _header_currency(h: str):
    if re.search(r"\b(usd|dollars?)\b", h):
        return "USD"
    if re.search(r"\b(naira|ngn)\b", h):
        return "NGN"
    return None


def sheet_currency(title: str, headers) -> str | None:
    """USD or NGN when the sheet is for one currency only (by its name, else by its money headers)."""
    t = _norm(title)
    usd, ngn = bool(re.search(r"\b(usd|dollars?|\$)\b", t)), bool(re.search(r"\b(ngn|naira)\b", t))
    if usd != ngn:
        return "USD" if usd else "NGN"
    curs = {_header_currency(h) for h in headers if h} - {None}
    return curs.pop() if len(curs) == 1 else None


# sheets named like the tracker's own tabs ("All Invoices USD", "Outstanding WCC - Agbami", ...)
OUTSTANDING = re.compile(r"\bou\w*an\w*d")  # outstanding, oustanading, outsanding ...


def _is_outstanding_title(t: str) -> bool:
    return bool(OUTSTANDING.search(t))


def _kind_from_title(title: str):
    t = _norm(title)
    if "payment" in t and "analysis" in t:
        return "PAID"
    if _is_outstanding_title(t) and "wcc" in t:
        return "OUT_WCC"
    if _is_outstanding_title(t) and "inv" in t:
        return "OUT_INV"
    if "sent" in t and "wcc" in t:
        return "SENT_WCC"
    if ("all" in t or "sent" in t) and "inv" in t:
        return "SENT_INV"
    return None


# BORR/Helix layouts are told apart by their own headers; then the sheet name; then these
GENERIC_SIGNATURES = [
    ("PAID", {"amount receivable", "invoice no"}),
    ("OUT_INV", {"invoice number", "expected payment date", "customer name"}),
    ("SENT_WCC", {"pfi number"}),
    ("OUT_WCC", {"rig", "submission date", "customer name"}),
]
INVOICE_HEADERS = {"invoice no", "invoice number"}


def _kind(headers, title=""):
    hs = set(headers)
    if any(kind.startswith("BH_") and need <= hs for kind, need in SIGNATURES):
        # BORR/Helix layout: the sheet name says which list it is
        t = _norm(title)
        if "payment" in t and "analysis" in t:
            return "BH_PAID"
        if _is_outstanding_title(t):
            return "BH_OUT"
        return "BH_ALL"
    bare = {_bare(h) for h in hs if h}
    # a header row must at least name the customer or the invoice
    if not (bare & ({"customer name", "name"} | INVOICE_HEADERS)):
        return None
    by_title = _kind_from_title(title)
    if by_title:
        return by_title
    for kind, need in GENERIC_SIGNATURES:
        if need <= bare:
            return kind
    if {"customer name", "value of work done"} <= bare:
        return "SENT_INV" if bare & INVOICE_HEADERS else "OUT_WCC"
    return None


# money headers without a currency word: the sheet's currency decides the field
BARE_MONEY = {
    "value of work done": "value", "invoiced amount submitted": "invoiced", "invoiced amount": "invoiced",
    "amount receivable": "net", "net amount receivable": "net", "vat": "vat", "wht": "wht", "ncd": "ncd",
}


def _field_for(h, fields, cur):
    if h in fields:
        return fields[h]
    base = _bare(h)
    if base in fields:
        return fields[base]
    if cur and base in BARE_MONEY:
        return BARE_MONEY[base] + ("Usd" if cur == "USD" else "Ngn")
    return None


def read_workbook(data: bytes):
    """[(sheet name, kind, [row dict])] for every sheet that looks like a tracker sheet.
    One-currency sheets ("All Invoices USD") put "_currency" on each row."""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        for i, cells in enumerate(rows[:20]):
            headers = _headers(cells)
            kind = _kind(headers, ws.title)
            if not kind:
                continue
            fields = {**COMMON, **SPECS[kind]}
            cur = sheet_currency(ws.title, headers) if not kind.startswith("BH_") else None
            cols = [(h, _field_for(h, fields, cur)) for h in headers]
            parsed = []
            for cells2 in rows[i + 1:]:
                r = {}
                for (h, f), v in zip(cols, cells2, strict=False):
                    if f and v not in (None, "") and f not in r:
                        r[f] = v
                        if f in ("invoiceAmount", "gross", "vat") and h.endswith((" usd", " ngn")):
                            r["currency"] = h[-3:].upper()
                if kind == "BH_PAID":
                    _bh_payment_ref(headers, cells2, r)
                _split_remarks(r)
                # skip blank and total lines
                if not (r.get("customer") or r.get("invoiceNumber")):
                    continue
                if str(r.get("customer", "")).strip().lower() in {"total", "grand total", "sub total", "subtotal"}:
                    continue
                if cur:
                    r["_currency"] = cur
                parsed.append(r)
            out.append((ws.title, kind, parsed))
            break
    return out


# ---------------------------------------------------------------- values


CURRENCY_LABELS = {"usd", "ngn", "naira", "dollar", "dollars", "usd ngn", "ngn usd"}
POSTING_REF = re.compile(r"\b(posted|sap)\b|^ref:", re.I)


def _split_remarks(r):
    """
    The 'Remarks-Payment Advice' cells (several columns under one merged header):
      a date            the payment date
      a number          the amount received for the batch (kept as a note, never a payment advice)
      "POSTED-SAP-123"  the posting reference (kept, never a payment advice)
      "USD" / "NGN"     column labels: ignored
      other text        the payment advice
    """
    texts, amounts = [], []
    for k in ("paRemark1", "paRemark2", "paRemark3", "paRemark4", "paRemark5"):
        v = r.pop(k, None)
        if v in (None, ""):
            continue
        if isinstance(v, (int, float, Decimal)):
            amounts.append(f"{float(v):,.2f}")
            continue
        d = _date(v)
        if d and not r.get("paymentDate"):
            r["paymentDate"] = d
            continue
        t = _text(v)
        if not t or t.lower() in CURRENCY_LABELS or t == "**":
            continue
        if POSTING_REF.search(t):
            r["paymentRef"] = t[:200]
        else:
            texts.append(t)
    if texts:
        r["paymentAdvice"] = " ".join(texts)
    if amounts:
        r["batchAmounts"] = ", ".join(amounts)


def _num(v):
    if v in (None, ""):
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = re.sub(r"[^\d.\-]", "", str(v))
    try:
        return Decimal(s) if s not in ("", "-", ".") else None
    except InvalidOperation:
        return None


def _date(v):
    """ISO date text, or None. Excel dates, serial numbers and day-first text."""
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (int, float)) and 20000 < v < 80000:  # Excel serial day
        return (date(1899, 12, 30) + timedelta(days=int(v))).isoformat()
    s = str(v).strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d-%b-%Y", "%d-%b-%y", "%d %b %Y", "%d %B %Y",
                "%Y-%m-%d", "%d.%m.%Y", "%b %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _text(v):
    if v in (None, ""):
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%b %Y")
    return str(v).strip()


NUMBER_RE = re.compile(r"[A-Z]{2,}[A-Z0-9\-]*\d{4,}", re.I)


def invoice_numbers(cell) -> list:
    """'UNLSNEPCO261019, UNLSNEPCO261020' -> both numbers."""
    return [m.upper() for m in NUMBER_RE.findall(str(cell or ""))]


def _find(number):
    """(type, object) of the document with this number, or (None, None)."""
    inv = Invoice.objects.filter(invoice_number__iexact=number).first()
    if inv:
        return "INVOICE", inv
    li = LocationInvoice.objects.filter(invoice_number__iexact=number).first()
    if li:
        return "LOCATION_INVOICE", li
    dn = DebitNote.objects.filter(debit_note_number__iexact=number).first()
    if dn:
        return "DEBIT_NOTE", dn
    return None, None


PAYMENT_MODEL = {
    "INVOICE": (InvoicePayment, "invoice_id"),
    "LOCATION_INVOICE": (LocationInvoicePayment, "location_invoice_id"),
    "DEBIT_NOTE": (DebitNotePayment, "debit_note_id"),
}


def _payment_values(kind, r, currency):
    """gross, wht, ncd, net (Decimals or None) for the document's currency."""
    if kind == "PAID":
        sfx = "Usd" if currency == "USD" else "Ngn"
        gross = _num(r.get(f"invoiced{sfx}"))
        wht, ncd, net = _num(r.get(f"wht{sfx}")), _num(r.get(f"ncd{sfx}")), _num(r.get(f"net{sfx}"))
    else:
        gross = _num(r.get("gross")) or _num(r.get("invoiceAmount"))
        wht, ncd, net = _num(r.get("wht")), _num(r.get("ncd")), _num(r.get("net"))
    if net is None and gross is not None:
        net = gross - (wht or 0) - (ncd or 0)
    return gross, wht, ncd, net


def _is_paid_row(kind, r):
    if kind == "BH_PAID":
        return True
    if kind == "BH_OUT":
        return bool(_date(r.get("paymentDate")))
    if kind == "PAID":
        status = str(r.get("status") or "").strip().lower()
        return not status or ("paid" in status and "unpaid" not in status and "part" not in status)
    return False


# ---------------------------------------------------------------- regularisation: outstanding on the tracker


def _says_paid(r) -> bool:
    text = " ".join(str(r.get(k) or "") for k in ("remark", "status")).lower()
    return "paid" in text and "unpaid" not in text and "part" not in text


def _outstanding_row(kind, r) -> bool:
    if _says_paid(r):
        return False
    return kind == "OUT_INV" or (kind == "BH_OUT" and not _is_paid_row("BH_OUT", r))


def paid_on_upload(sheets) -> set:
    """Invoice numbers shown as paid on any sheet of this upload (those are never marked unpaid)."""
    out = set()
    for _sheet, kind, rows in sheets:
        for r in rows:
            if (kind in PAYMENT_KINDS or kind == "BH_OUT") and _is_paid_row(kind, r):
                out.update(invoice_numbers(r.get("invoiceNumber")))
    return out


def unpaid_check(doc_type, obj):
    """
    The tracker says this document is outstanding. Returns (action, message):
      ("unpay", msg)  paid in the app with no payment advice: it will be marked unpaid
      ("keep", msg)   paid in the app but a payment advice exists, or paid through a bank receipt: left alone
      (None, "")      not paid in the app: nothing to do
    """
    if not getattr(obj, "paid", False):
        return None, ""
    number = getattr(obj, "invoice_number", None) or getattr(obj, "debit_note_number", "")
    advice = (getattr(obj, "payment_advice_number", None) or "").strip()
    if advice:
        return "keep", f"{number}: outstanding on the tracker but kept paid (payment advice {advice})"
    model, fk = PAYMENT_MODEL[doc_type]
    pays = list(model.objects.filter(**{fk: obj.id}))
    receipt_ids = {p.receipt_id for p in pays if p.receipt_id}
    if receipt_ids:
        with_advice = [r.payment_advice_number for r in Receipt.objects.filter(id__in=receipt_ids) if r.payment_advice_number]
        if with_advice:
            return "keep", f"{number}: outstanding on the tracker but kept paid (payment advice {with_advice[0]})"
        return "keep", (f"{number}: outstanding on the tracker, but it was paid through a bank receipt on Receive Payment. "
                        "Undo it there if that payment was wrong.")
    total = sum((p.gross_amount or ZERO for p in pays), ZERO)
    removed = f", {len(pays)} payment record(s) of {total:,.2f} removed" if pays else ""
    return "unpay", f"{number}: marked unpaid (outstanding on the tracker, no payment advice){removed}"


def _unpay(doc_type, obj, counts):
    model, fk = PAYMENT_MODEL[doc_type]
    pays = list(model.objects.filter(**{fk: obj.id}))
    number = getattr(obj, "invoice_number", None) or getattr(obj, "debit_note_number", "")
    # kept on the import record, so a wrong regularisation can be put back by hand
    counts.setdefault("unpaidDetails", []).append({
        "documentType": doc_type, "id": obj.id, "number": number,
        "payments": [{"date": p.payment_date, "gross": float(p.gross_amount or 0), "net": float(p.net_amount_received or 0),
                      "wht": float(p.wht_amount or 0), "ncd": float(p.ncd_amount or 0), "reference": p.reference or ""}
                     for p in pays],
    })
    model.objects.filter(id__in=[p.id for p in pays]).delete()
    obj.paid = False
    fields = ["paid"]
    if hasattr(obj, "paid_date"):
        obj.paid_date = None
        fields.append("paid_date")
    if hasattr(obj, "updated_at"):
        obj.updated_at = timezone.now()
        fields.append("updated_at")
    obj.save(update_fields=fields)
    counts["unpaid"] = counts.get("unpaid", 0) + 1


# ---------------------------------------------------------------- invoices missing from the app

INVOICE_KINDS = {"OUT_INV", "PAID", "BH_OUT", "BH_PAID"}
MONTHS = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER",
          "NOVEMBER", "DECEMBER"]
TWO = Decimal("0.01")


def _period(v):
    """'MARCH 2026' like the app, from a date, 'Mar 2026', 'March, 2026' ..."""
    if isinstance(v, (datetime, date)):
        return f"{MONTHS[v.month - 1]} {v.year}"
    s = _text(v).upper()
    m = re.match(r"([A-Z]+)[\s,\-/]*'?(\d{2,4})", s)
    if m:
        name = next((x for x in MONTHS if x.startswith(m.group(1)[:3])), None)
        year = m.group(2) if len(m.group(2)) == 4 else f"20{m.group(2)}"
        if name:
            return f"{name} {year}"
    return s


def _month_end(period):
    try:
        name, year = period.split()
        m = MONTHS.index(name) + 1
        nxt = date(int(year) + (m == 12), m % 12 + 1, 1)
        return (nxt - timedelta(days=1)).isoformat()
    except (ValueError, IndexError):
        return None


def _client_for(number, client_ids):
    """The picked client whose code is in the invoice number (longest code wins), else the only one picked."""
    from api.models import Client

    clients = list(Client.objects.filter(id__in=client_ids))
    if len(clients) == 1:
        return clients[0]
    body = re.sub(r"^UNL", "", number.upper())
    hits = [c for c in clients if c.code and re.sub(r"[^A-Z0-9]", "", c.code.upper()) in re.sub(r"[^A-Z0-9]", "", body)]
    return max(hits, key=lambda c: len(c.code)) if hits else None


def new_invoice(kind, r, number, client_ids):
    """(field values, None) for an invoice to add, or (None, why it can't be added)."""
    if not client_ids:
        return None, f"{number} is not in the app (pick the client to add it)"
    client = _client_for(number, client_ids)
    if not client:
        return None, f"{number} is not in the app, and its client could not be told from the number"
    if kind in ("BH_OUT", "BH_PAID"):
        cur = r.get("currency") or "USD"
        base = _num(r.get("invoiceAmount"))
        markup = _num(r.get("markup")) or ZERO
        vat = _num(r.get("vat"))
        total = _num(r.get("gross"))
        if base is None and total is None:
            return None, f"{number} is not in the app and its row has no amount"
        if base is None:
            base = (total / Decimal("1.075") - markup).quantize(TWO)
        sub_b = base + markup
        vat = vat if vat is not None else (sub_b * Decimal("0.075")).quantize(TWO)
        total = total if total is not None else sub_b + vat
        invoice_date = _date(r.get("invoiceDate"))
    else:
        ngn, usd = _num(r.get("invoicedNgn")), _num(r.get("invoicedUsd"))
        if ngn and usd:
            return None, f"{number} is not in the app and its row has both a Naira and a Dollar amount"
        if not (ngn or usd):
            return None, f"{number} is not in the app and its row has no amount"
        cur = "NGN" if ngn else "USD"
        total = ngn or usd
        value = _num(r.get("valueNgn" if cur == "NGN" else "valueUsd"))
        base = value if value and value <= total else (total / Decimal("1.075")).quantize(TWO)
        markup, sub_b = ZERO, base
        vat = total - base
        invoice_date = None
    period = _period(r.get("month"))
    invoice_date = invoice_date or _date(r.get("submittedDate")) or _month_end(period) or timezone.localdate().isoformat()
    description = _text(r.get("serviceType")) or "Added from the offline tracker"
    return {
        "invoice_number": number,
        "client_id": client.id,
        "invoice_date": invoice_date,
        "invoice_type": "NONE",
        "rig_well_name": _text(r.get("rig")),
        "period": period,
        "currency": cur,
        "description": description,
        "markup_percent": (markup / base * 100).quantize(TWO) if base and markup else ZERO,
        "line_items": [{"serialNo": 1, "description": description, "qty": 1, "rate": float(base), "amount": float(base)}],
        "sub_total_a": base,
        "service_charge": markup,
        "sub_total_b": sub_b,
        "vat": vat,
        "total": total,
        "source": "TRACKER",
    }, None


def missing_invoices(sheets, client_ids):
    """({number: field values}, [problems]) for invoice numbers on the tracker that the app does not have."""
    found, problems = {}, []
    for _sheet, kind, rows in sheets:
        if kind not in INVOICE_KINDS:
            continue
        for r in rows:
            numbers = invoice_numbers(r.get("invoiceNumber"))
            missing = [n for n in numbers if n not in found and _find(n)[1] is None]
            if not missing:
                continue
            if len(numbers) > 1:
                problems += [f"{n} is not in the app; its row lists {len(numbers)} invoices, so the amount can't be split"
                             for n in missing]
                continue
            values, why = new_invoice(kind, r, missing[0], client_ids)
            if values:
                found[missing[0]] = values
                problems = [p for p in problems if not p.startswith(f"{missing[0]} ")]
            elif not any(p.startswith(f"{missing[0]} ") for p in problems):
                problems.append(why)
    problems = [p for p in problems if p.split(" ", 1)[0] not in found]
    return found, problems


def _create_invoices(found):
    from api.lib import banks

    created = 0
    for values in found.values():
        try:
            account = banks.resolve_bank(values["client_id"], values["currency"])
        except Exception:  # noqa: BLE001  (no default bank: the invoice is kept without one)
            account = None
        Invoice.objects.create(
            **values,
            bank_account_id=account.id if account else None,
            bank_account_snapshot=banks.snapshot(account) if account else None,
            is_split=False,
        )
        created += 1
    return created


# ---------------------------------------------------------------- plan and apply


def client_key(client_ids) -> str:
    """'3,7' for the picked clients (sorted), used to replace an earlier upload for the same clients."""
    return ",".join(str(i) for i in sorted({int(i) for i in client_ids or []}))


def _other_client(obj, client_ids):
    """Client code when the document belongs to a client that was not picked, else None."""
    if not client_ids or obj.client_id in client_ids:
        return None
    from api.models import Client

    c = Client.objects.filter(id=obj.client_id).first()
    return c.code if c else str(obj.client_id)


def plan(sheets, client_ids=None, add_missing=False):
    """What the upload would do. [{sheet, kind, rowIndex, invoiceNumbers, changes, problems}]"""
    client_ids = {int(i) for i in client_ids or []}
    new, new_problems = missing_invoices(sheets, client_ids) if add_missing else ({}, [])
    added_note = set()
    paid_here = paid_on_upload(sheets)
    out = []
    for sheet, kind, rows in sheets:
        for n, r in enumerate(rows, start=1):
            item = {"sheet": sheet, "kind": kind, "row": n, "customer": _text(r.get("customer")),
                    "invoiceNumbers": invoice_numbers(r.get("invoiceNumber")), "changes": [], "problems": [],
                    "matches": [], "kept": []}
            for number in item["invoiceNumbers"]:
                doc_type, obj = _find(number)
                if not obj and number in new:
                    if number not in added_note:
                        v = new[number]
                        item["changes"].append(f"{number}: added to the app ({v['currency']} {v['total']:,.2f})")
                        added_note.add(number)
                    continue
                if not obj:
                    why = next((p for p in new_problems if p.startswith(f"{number} ")), f"{number} is not in the app")
                    item["problems"].append(why)
                    continue
                other = _other_client(obj, client_ids)
                if other:
                    item["problems"].append(f"{number} belongs to {other}, not the client you picked")
                    continue
                item["matches"].append({"documentType": doc_type, "id": obj.id, "number": number})
                submitted = _date(r.get("submittedDate"))
                if submitted and not getattr(obj, "sent_date", None) and hasattr(obj, "sent_date"):
                    item["changes"].append(f"{number}: sent date {submitted}")
                expected = _date(r.get("expectedDate"))
                if expected and hasattr(obj, "due_date") and not obj.due_date:
                    item["changes"].append(f"{number}: due date {expected}")
                if _outstanding_row(kind, r) and number not in paid_here:
                    action, msg = unpaid_check(doc_type, obj)
                    if action == "unpay":
                        item["changes"].append(msg)
                    elif action == "keep":
                        item["kept"].append(msg)
                if kind in PAYMENT_KINDS or kind == "BH_OUT":
                    if _is_paid_row(kind, r):
                        model, fk = PAYMENT_MODEL[doc_type]
                        if model.objects.filter(**{fk: obj.id}).exists() or getattr(obj, "paid", False):
                            continue
                        item["changes"].append(f"{number}: payment recorded, marked paid")
            out.append(item)
    return out


def apply(sheets, filename, user, client_ids=None, add_missing=False, tracker_type="INVOICES") -> dict:
    """Saves every row and applies the changes. Returns counts.
    Only the rows of this tracker type are replaced: the WCC tracker never touches invoice rows."""
    client_ids = {int(i) for i in client_ids or []}
    key = client_key(client_ids)
    type_kinds = TRACKER_TYPES[tracker_type]
    counts = {"type": tracker_type, "rows": 0, "added": 0, "sentDates": 0, "dueDates": 0, "payments": 0, "unpaid": 0, "notFound": 0, "otherClient": 0}
    with transaction.atomic():
        if add_missing:
            # first, so the rows below find them and fill in sent dates, due dates and payments
            counts["added"] = _create_invoices(missing_invoices(sheets, client_ids)[0])
        imp = TrackerImport.objects.create(
            filename=filename[:255], uploaded_by_user_id=str(getattr(user, "id", "") or ""),
            client_ids=sorted(client_ids),
        )
        if key:
            # a re-upload for the same client(s) replaces their earlier tracker of the same type
            TrackerRow.objects.filter(client_key=key, kind__in=type_kinds).delete()
        if not key:
            # no client picked: replace earlier rows of the same kind for the same customers
            # (once per kind: a tracker has a USD and an NGN sheet of each kind)
            by_kind = {}
            for _sheet, kind, rows in sheets:
                by_kind.setdefault(kind, set()).update(_text(r.get("customer")).upper() for r in rows if r.get("customer"))
            for kind, customers in by_kind.items():
                TrackerRow.objects.filter(kind=kind, customer_key__in=customers, client_key="").delete()
        paid_here = paid_on_upload(sheets)
        for sheet, kind, rows in sheets:
            for n, r in enumerate(rows, start=1):
                numbers = invoice_numbers(r.get("invoiceNumber"))
                matched = []
                for number in numbers:
                    doc_type, obj = _find(number)
                    if not obj:
                        counts["notFound"] += 1
                        continue
                    if _other_client(obj, client_ids):
                        counts["otherClient"] += 1
                        continue
                    matched.append(f"{doc_type}:{obj.id}")
                    _update_doc(kind, r, doc_type, obj, counts, imp.id)
                    if _outstanding_row(kind, r) and number not in paid_here:
                        if unpaid_check(doc_type, obj)[0] == "unpay":
                            _unpay(doc_type, obj, counts)
                TrackerRow.objects.create(
                    tracker_import_id=imp.id, kind=kind, sheet_name=sheet[:100], row_number=n,
                    customer=_text(r.get("customer"))[:200], customer_key=_text(r.get("customer")).upper()[:200],
                    month_of_service=_text(r.get("month"))[:60], service_type=_text(r.get("serviceType"))[:300],
                    rig=_text(r.get("rig"))[:100], invoice_numbers=", ".join(numbers), client_key=key,
                    matched=", ".join(matched), data=_jsonable(r),
                )
                counts["rows"] += 1
        imp.counts = counts
        imp.save(update_fields=["counts"])
    return counts


def _update_doc(kind, r, doc_type, obj, counts, import_id):
    fields = []
    submitted = _date(r.get("submittedDate"))
    if submitted and hasattr(obj, "sent_date") and not obj.sent_date:
        obj.sent_date = submitted
        fields.append("sent_date")
        counts["sentDates"] += 1
    if hasattr(obj, "due_date"):
        # due date follows the app's rule (sent date + payment terms); the tracker's date only
        # where the app can't work one out
        from api.lib import due_dates
        from api.models import Client

        before = obj.due_date
        due_dates.refresh(obj, Client.objects.filter(id=obj.client_id).first())
        expected = _date(r.get("expectedDate"))
        if not obj.due_date and expected:
            obj.due_date = expected
        if obj.due_date != before:
            fields.append("due_date")
            counts["dueDates"] += 1
    if (kind in PAYMENT_KINDS or kind == "BH_OUT") and _is_paid_row(kind, r):
        model, fk = PAYMENT_MODEL[doc_type]
        if not model.objects.filter(**{fk: obj.id}).exists() and not getattr(obj, "paid", False):
            currency = getattr(obj, "split_currency", None) or getattr(obj, "currency", "NGN")
            gross, wht, ncd, net = _payment_values(kind, r, currency)
            if gross is not None or net is not None:
                pay_date = (_date(r.get("paymentDate")) or _date(r.get("expectedDate"))
                            or _date(r.get("submittedDate")) or timezone.localdate().isoformat())
                model.objects.create(
                    **{fk: obj.id}, payment_date=pay_date, gross_amount=gross if gross is not None else net,
                    wht_amount=wht, ncd_amount=ncd, net_amount_received=net if net is not None else gross,
                    reference=" - ".join(
                        x for x in ("From offline tracker", str(r.get("paymentAdvice") or ""), str(r.get("paymentRef") or ""),
                                  str(r.get("bank") or "")) if x
                    )[:200],
                )
                counts["payments"] += 1
            if hasattr(obj, "paid"):
                obj.paid = True
                fields.append("paid")
    if r.get("paymentAdvice") and hasattr(obj, "payment_advice_number") and not obj.payment_advice_number:
        obj.payment_advice_number = str(r["paymentAdvice"])[:200]
        fields.append("payment_advice_number")
    if fields:
        if hasattr(obj, "updated_at"):
            obj.updated_at = timezone.now()
            fields.append("updated_at")
        obj.save(update_fields=fields)


def _jsonable(r):
    out = {}
    for k, v in r.items():
        if isinstance(v, (datetime, date)):
            out[k] = v.isoformat()[:10]
        elif isinstance(v, Decimal):
            out[k] = float(v)
        else:
            out[k] = v
    return out
