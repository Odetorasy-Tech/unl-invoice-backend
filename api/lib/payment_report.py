"""
Payment IDs, the payment detail and the payment report.

A payment is a Receipt: money that came in from a client. When it is knocked off, one payment
line is written on each invoice, location invoice or debit note it paid (InvoicePayment,
LocationInvoicePayment, DebitNotePayment, tied back by receipt_id). Each line carries the
gross settled and what the client withheld: VAT deducted, WHT, NCD, cabotage and bank charges.

Payments recorded straight on a document (without a receipt, e.g. from Tracking) have no
payment ID; the report still lists them, one per document, so the totals are complete.
"""
from collections import OrderedDict
from decimal import Decimal

from django.db import connection
from django.utils import timezone

from api.lib.business import company_profile as company
from api.models import (
    Client, DebitNote, DebitNotePayment, Invoice, InvoicePayment, LocationInvoice, LocationInvoicePayment,
    PaymentAdvice, Receipt,
)

ZERO = Decimal("0")
SOURCES = (
    ("INVOICE", Invoice, InvoicePayment, "invoice_id", "invoice_number", "/invoices/{id}"),
    ("LOCATION_INVOICE", LocationInvoice, LocationInvoicePayment, "location_invoice_id", "invoice_number", "/location-invoices/{id}"),
    ("DEBIT_NOTE", DebitNote, DebitNotePayment, "debit_note_id", "debit_note_number", "/debit-notes/{id}"),
)
AMOUNTS = ("gross", "vat", "wht", "ncd", "cabotage", "bankCharges", "otherDeductions", "totalDeductions", "net")


# ---------------------------------------------------------------- payment IDs

def id_prefix() -> str:
    return (company().get("paymentIdPrefix") or "PMT").strip().upper() or "PMT"


def next_payment_id(on_date=None) -> str:
    """<prefix>-<year>-<4 digits>, the next free one for that year (call inside a transaction)."""
    year = (on_date or timezone.localdate()).year
    prefix = f"{id_prefix()}-{year}-"
    if connection.vendor == "postgresql":
        with connection.cursor() as cur:  # the year's sequence itself is locked, even before its first payment
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"payment-id:{year}"])
    last = (Receipt.objects.select_for_update().filter(internal_id__startswith=prefix)
            .order_by("-internal_id").values_list("internal_id", flat=True).first())
    n = int(last.rsplit("-", 1)[1]) + 1 if last and last.rsplit("-", 1)[1].isdigit() else 1
    return f"{prefix}{n:04d}"


# ---------------------------------------------------------------- payment lines

def _d(v) -> Decimal:
    return Decimal(str(v)) if v not in (None, "") else ZERO


def _amounts(p) -> dict:
    gross, vat, wht, ncd = _d(p.gross_amount), _d(p.vat_deducted), _d(p.wht_amount), _d(p.ncd_amount)
    cabotage, charges = _d(p.cabotage_tax_amount), _d(p.bank_charges)
    other = cabotage + charges
    return {
        "gross": gross, "vat": vat, "wht": wht, "ncd": ncd, "cabotage": cabotage, "bankCharges": charges,
        "otherDeductions": other, "totalDeductions": vat + wht + ncd + other, "net": _d(p.net_amount_received),
    }


def lines(*, receipt_ids=None, date_from=None, date_to=None, client_id=None, currency=None) -> list[dict]:
    """Every payment line matching the filters, with its document. Dates are YYYY-MM-DD strings."""
    clients = {c.id: c for c in Client.objects.all()}
    out = []
    for kind, dmodel, pmodel, fk, number_field, href in SOURCES:
        qs = pmodel.objects.all()
        if receipt_ids is not None:
            qs = qs.filter(receipt_id__in=list(receipt_ids))
        if date_from:
            qs = qs.filter(payment_date__gte=str(date_from))
        if date_to:
            qs = qs.filter(payment_date__lte=str(date_to) + "\uffff")
        payments = list(qs.order_by("payment_date", "id"))
        docs = {d.id: d for d in dmodel.objects.filter(id__in={getattr(p, fk) for p in payments})}
        for p in payments:
            doc = docs.get(getattr(p, fk))
            doc_client = getattr(doc, "client_id", None) if doc else None
            doc_currency = (getattr(doc, "currency", None) or "NGN") if doc else "NGN"
            if client_id and doc_client != client_id:
                continue
            if currency and doc_currency != currency:
                continue
            c = clients.get(doc_client)
            out.append({
                "paymentLineId": p.id,
                "receiptId": p.receipt_id,
                "documentType": kind,
                "documentId": getattr(p, fk),
                "documentNumber": getattr(doc, number_field, "") if doc else f"(deleted {kind.lower()})",
                "href": href.format(id=getattr(p, fk)) if doc else None,
                "clientId": doc_client,
                "clientCode": c.code if c else "",
                "clientName": (getattr(doc, "client_name", None) or (c.name if c else "")) if doc else "",
                "currency": doc_currency,
                "paymentDate": (p.payment_date or "")[:10],
                "reference": p.reference or "",
                **_amounts(p),
            })
    out.sort(key=lambda r: (r["paymentDate"], r["documentNumber"]))
    return out


def _totals(rows) -> dict:
    t = {k: ZERO for k in AMOUNTS}
    for r in rows:
        for k in AMOUNTS:
            t[k] += r[k]
    return t


def _floats(d: dict) -> dict:
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in d.items()}


def _advices_by_receipt(receipt_ids) -> dict:
    out = {}
    for a in PaymentAdvice.objects.filter(receipt_id__in=list(receipt_ids), cancelled_at__isnull=True):
        out.setdefault(a.receipt_id, []).append({"id": a.id, "internalId": a.internal_id, "clientAdviceNumber": a.client_advice_number})
    return out


def _advices_by_line(keys) -> dict:
    """{(document type, payment line id): PA number} for payments recorded on the document."""
    out, by_type = {}, {}
    for t, i in keys:
        by_type.setdefault(t, []).append(i)
    for t, ids in by_type.items():
        for a in PaymentAdvice.objects.filter(source="DOCUMENT", payment_type=t, payment_line_id__in=ids,
                                              cancelled_at__isnull=True):
            out[(t, a.payment_line_id)] = a.client_advice_number or a.internal_id
    return out


# ---------------------------------------------------------------- one payment

def detail(r: Receipt) -> dict:
    from api.lib.receipts import receipt_json

    rows = lines(receipt_ids=[r.id])
    totals = _totals(rows)
    out = receipt_json(r)
    out["lines"] = [_floats(x) for x in rows]
    out["totals"] = _floats(totals)
    # money that came in but is not yet knocked off onto documents
    out["unallocated"] = float(_d(r.amount) - totals["net"]) if r.status == "ALLOCATED" else float(_d(r.amount))
    out["advices"] = _advices_by_receipt([r.id]).get(r.id, [])
    return out


# ---------------------------------------------------------------- the report

def report(*, date_from=None, date_to=None, client_id=None, currency=None) -> dict:
    """Payments between two dates (date of payment), grouped by payment ID, with totals per currency."""
    rows = lines(date_from=date_from, date_to=date_to, client_id=client_id, currency=currency)
    receipts = {r.id: r for r in Receipt.objects.filter(id__in={x["receiptId"] for x in rows if x["receiptId"]})}
    advices = _advices_by_receipt(receipts.keys())
    line_advices = _advices_by_line([(x["documentType"], x["paymentLineId"]) for x in rows if not x["receiptId"]])
    groups: "OrderedDict[str, dict]" = OrderedDict()
    for x in rows:
        r = receipts.get(x["receiptId"]) if x["receiptId"] else None
        key = f"R{r.id}" if r else f"L{x['documentType']}{x['paymentLineId']}"
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "key": key,
                "receiptId": r.id if r else None,
                "paymentId": (r.internal_id or f"#{r.id}") if r else "",
                "recordedOnDocument": not r,
                "clientId": x["clientId"], "clientCode": x["clientCode"], "clientName": x["clientName"],
                "currency": x["currency"],
                "date": r.received_date.isoformat() if r else x["paymentDate"],
                "bankReference": (r.bank_reference if r else x["reference"]) or "",
                "adviceNumbers": ", ".join(a["clientAdviceNumber"] or a["internalId"] for a in advices.get(r.id, [])) if r
                else line_advices.get((x["documentType"], x["paymentLineId"]), ""),
                "received": float(_d(r.amount)) if r else None,
                "lines": [],
            }
        g["lines"].append(x)
    payments = []
    by_currency: dict = {}
    for g in groups.values():
        t = _totals(g["lines"])
        g["totals"] = _floats(t)
        g["documents"] = ", ".join(x["documentNumber"] for x in g["lines"])
        g["lines"] = [_floats(x) for x in g["lines"]]
        payments.append(g)
        cur = by_currency.setdefault(g["currency"], {"count": 0, **{k: ZERO for k in AMOUNTS}})
        cur["count"] += 1
        for k in AMOUNTS:
            cur[k] += t[k]
    payments.sort(key=lambda g: (g["date"], g["paymentId"]), reverse=True)
    return {
        "from": str(date_from) if date_from else None,
        "to": str(date_to) if date_to else None,
        "payments": payments,
        "totals": {cur: _floats(v) for cur, v in sorted(by_currency.items())},
    }


# ---------------------------------------------------------------- Excel

LINE_COLUMNS = [
    ("paymentId", "Payment ID", 16), ("date", "Date received", 13), ("clientCode", "Client", 10),
    ("documentNumber", "Document", 24), ("currency", "Cur", 6), ("gross", "Gross settled", 15),
    ("vat", "VAT deducted", 14), ("wht", "WHT", 13), ("ncd", "NCD", 12), ("cabotage", "Cabotage", 12),
    ("bankCharges", "Bank charges", 13), ("totalDeductions", "Total deductions", 15), ("net", "Net received", 15),
    ("bankReference", "Bank reference", 18), ("adviceNumbers", "Payment advice", 18),
]
MONEY = {"gross", "vat", "wht", "ncd", "cabotage", "bankCharges", "totalDeductions", "net"}


def report_rows(data: dict) -> list[dict]:
    """One row per document paid, then a total row per currency."""
    from api.reports.kit import app_url

    rows = []
    for g in data["payments"]:
        link = app_url(f"/payments/{g['receiptId']}") if g.get("receiptId") else None
        for x in g["lines"]:
            rows.append({**x, "paymentId": g["paymentId"] or "(on the document)", "date": g["date"],
                         "bankReference": g["bankReference"], "adviceNumbers": g["adviceNumbers"], "_link": link})
    for cur, t in data["totals"].items():
        rows.append({"paymentId": f"TOTAL {cur}", "documentNumber": f"{t['count']} payment(s)", "currency": cur,
                     **{k: t[k] for k in MONEY}, "_bold": True})
    return rows


def workbook(data: dict, title: str) -> bytes:
    from api.lib.xlsx_report import build_report

    return build_report(title, LINE_COLUMNS, report_rows(data), money_keys=MONEY)
