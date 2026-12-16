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
    TrackerImport,
    TrackerRow,
)


def _norm(h) -> str:
    return re.sub(r"[^a-z0-9%]+", " ", str(h or "").lower()).strip()


# header text (normalised) -> field, per sheet kind. Duplicated headers ("Payment Date" twice)
# are numbered in order: "payment date", "payment date 2".
COMMON = {
    "s n": "sn", "s no": "sn",
    "month of service": "month",
    "type of service": "serviceType",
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
        "remarks payment advice +2": "paRemark3",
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
    "BH_PAID": {
        "service description": "serviceType", "invoice number": "invoiceNumber", "invoice date": "invoiceDate",
        "invoice amount usd": "invoiceAmount", "invoice amount ngn": "invoiceAmount",
        "mark up 10%": "markup", "mark up": "markup", "7 5% vat usd": "vat", "7 5% vat ngn": "vat",
        "gross amount usd": "gross", "gross amount ngn": "gross", "submission date": "submittedDate",
        "payment date": "expectedDate", "no of days": "days", "wht deducted 5%": "wht", "wht deducted": "wht",
        "net amount receivable": "net", "payment date 2": "paymentDate", "aging days": "aging", "bank": "bank",
    },
    "SENT_INV": {},
}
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
    "SENT_INV": "Sent invoices",
    "OUT_WCC": "Outstanding WCC",
    "SENT_WCC": "Sent WCC",
    "PAID": "Payment analysis",
    "BH_OUT": "BORR/Helix outstanding",
    "BH_PAID": "BORR/Helix payment analysis",
}
PAYMENT_KINDS = {"PAID", "BH_PAID"}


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


def _kind(headers):
    hs = set(headers)
    for kind, need in SIGNATURES:
        if need <= hs:
            return kind
    return None


def read_workbook(data: bytes):
    """[(sheet name, kind, [row dict])] for every sheet that looks like a tracker sheet."""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        for i, cells in enumerate(rows[:20]):
            headers = _headers(cells)
            kind = _kind(headers)
            if not kind:
                continue
            fields = {**COMMON, **SPECS[kind]}
            parsed = []
            for cells2 in rows[i + 1:]:
                r = {}
                for h, v in zip(headers, cells2, strict=False):
                    if h in fields and v not in (None, ""):
                        r[fields[h]] = v
                _split_remarks(r)
                # skip blank and total lines
                if not (r.get("customer") or r.get("invoiceNumber")):
                    continue
                if str(r.get("customer", "")).strip().lower() in {"total", "grand total", "sub total", "subtotal"}:
                    continue
                parsed.append(r)
            out.append((ws.title, kind, parsed))
            break
    return out


# ---------------------------------------------------------------- values


def _split_remarks(r):
    """The 'Remarks-Payment Advice' cells: a date is the payment date, text is the payment advice."""
    texts = []
    for k in ("paRemark1", "paRemark2", "paRemark3"):
        v = r.pop(k, None)
        if v in (None, ""):
            continue
        d = None if isinstance(v, (int, float, Decimal)) else _date(v)  # numbers are PA numbers, not dates
        if d and not r.get("paymentDate"):
            r["paymentDate"] = d
        else:
            texts.append(_text(v) if not isinstance(v, (int, float)) else str(v))
    if texts:
        r["paymentAdvice"] = " ".join(texts)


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


# ---------------------------------------------------------------- plan and apply


def plan(sheets):
    """What the upload would do. [{sheet, kind, rowIndex, invoiceNumbers, changes, problems}]"""
    out = []
    for sheet, kind, rows in sheets:
        for n, r in enumerate(rows, start=1):
            item = {"sheet": sheet, "kind": kind, "row": n, "customer": _text(r.get("customer")),
                    "invoiceNumbers": invoice_numbers(r.get("invoiceNumber")), "changes": [], "problems": [],
                    "matches": []}
            for number in item["invoiceNumbers"]:
                doc_type, obj = _find(number)
                if not obj:
                    item["problems"].append(f"{number} is not in the app")
                    continue
                item["matches"].append({"documentType": doc_type, "id": obj.id, "number": number})
                submitted = _date(r.get("submittedDate"))
                if submitted and not getattr(obj, "sent_date", None) and hasattr(obj, "sent_date"):
                    item["changes"].append(f"{number}: sent date {submitted}")
                expected = _date(r.get("expectedDate"))
                if expected and hasattr(obj, "due_date") and not obj.due_date:
                    item["changes"].append(f"{number}: due date {expected}")
                if kind in PAYMENT_KINDS or kind == "BH_OUT":
                    if _is_paid_row(kind, r):
                        model, fk = PAYMENT_MODEL[doc_type]
                        if model.objects.filter(**{fk: obj.id}).exists() or getattr(obj, "paid", False):
                            continue
                        item["changes"].append(f"{number}: payment recorded, marked paid")
            out.append(item)
    return out


def apply(sheets, filename, user) -> dict:
    """Saves every row and applies the changes. Returns counts."""
    counts = {"rows": 0, "sentDates": 0, "dueDates": 0, "payments": 0, "notFound": 0}
    with transaction.atomic():
        imp = TrackerImport.objects.create(filename=filename[:255], uploaded_by_user_id=str(getattr(user, "id", "") or ""))
        for sheet, kind, rows in sheets:
            customers = {_text(r.get("customer")).upper() for r in rows if r.get("customer")}
            # a re-upload replaces this sheet's earlier rows for the same customers
            TrackerRow.objects.filter(kind=kind, customer_key__in=customers).delete()
            for n, r in enumerate(rows, start=1):
                numbers = invoice_numbers(r.get("invoiceNumber"))
                matched = []
                for number in numbers:
                    doc_type, obj = _find(number)
                    if not obj:
                        counts["notFound"] += 1
                        continue
                    matched.append(f"{doc_type}:{obj.id}")
                    _update_doc(kind, r, doc_type, obj, counts, imp.id)
                TrackerRow.objects.create(
                    tracker_import_id=imp.id, kind=kind, sheet_name=sheet[:100], row_number=n,
                    customer=_text(r.get("customer"))[:200], customer_key=_text(r.get("customer")).upper()[:200],
                    month_of_service=_text(r.get("month"))[:60], service_type=_text(r.get("serviceType"))[:300],
                    rig=_text(r.get("rig"))[:100], invoice_numbers=", ".join(numbers),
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
    expected = _date(r.get("expectedDate"))
    if expected and hasattr(obj, "due_date") and not obj.due_date:
        obj.due_date = expected
        fields.append("due_date")
        counts["dueDates"] += 1
    if (kind in PAYMENT_KINDS or kind == "BH_OUT") and _is_paid_row(kind, r):
        model, fk = PAYMENT_MODEL[doc_type]
        if not model.objects.filter(**{fk: obj.id}).exists() and not getattr(obj, "paid", False):
            currency = getattr(obj, "split_currency", None) or getattr(obj, "currency", "NGN")
            gross, wht, ncd, net = _payment_values(kind, r, currency)
            if gross is not None or net is not None:
                pay_date = (_date(r.get("paymentDate")) or _date(r.get("expectedDate"))
                            or _date(r.get("submittedDate")) or date.today().isoformat())
                model.objects.create(
                    **{fk: obj.id}, payment_date=pay_date, gross_amount=gross if gross is not None else net,
                    wht_amount=wht, ncd_amount=ncd, net_amount_received=net if net is not None else gross,
                    reference=" - ".join(
                        x for x in ("From offline tracker", str(r.get("paymentAdvice") or ""), str(r.get("bank") or "")) if x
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
