"""
Monday report: last week's (Mon-Sun) invoices sent, payments received, and
everything still outstanding, grouped by report name (client label and
splits, e.g. SPDC -> "Renaissance", SNEPCO -> "SNEPCO NATT" / "SNEPCO Q7000").

WHT and NCD come from the payments as recorded. VAT is not deducted.
"""
from collections import defaultdict
from datetime import date, timedelta

from api.lib.tracking import _description, invoice_amount_due, pending_payments, today
from api.lib.xlsx_report import build_workbook
from api.models import (
    AutomationSettings,
    Client,
    DebitNote,
    DebitNotePayment,
    Invoice,
    InvoicePayment,
    LocationInvoice,
    LocationInvoicePayment,
)

from .common import Labeller, money, send_email

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def last_week(ref: date | None = None):
    t = ref or today()
    start = t - timedelta(days=t.weekday() + 7)
    return start, start + timedelta(days=6)


def _texts(doc_type, obj):
    if doc_type == "INVOICE":
        return (obj.rig_well_name, obj.description, obj.po_number, obj.period, _description(doc_type, obj))
    if doc_type == "LOCATION_INVOICE":
        return (obj.location_name, obj.po_number, obj.period)
    return (obj.description,)


def _currency(doc_type, obj):
    if doc_type == "INVOICE" and obj.is_split and obj.split_currency:
        return obj.split_currency
    return obj.currency


def _amount(doc_type, obj):
    if doc_type == "INVOICE":
        return float(invoice_amount_due(obj))
    if doc_type == "LOCATION_INVOICE":
        return float(obj.total)
    return float(obj.amount)


def _number(obj):
    return getattr(obj, "invoice_number", None) or getattr(obj, "debit_note_number", None)


def build(start: date, end: date):
    s, e = start.isoformat(), end.isoformat()
    clients = {c.id: c for c in Client.objects.all()}
    label = Labeller()

    def name(doc_type, obj):
        c = clients.get(obj.client_id)
        return label(obj.client_id, c.code if c else None, *_texts(doc_type, obj))

    sent = []
    for doc_type, qs in (
        ("INVOICE", Invoice.objects.filter(sent_date__gte=s, sent_date__lte=e + "~")),
        ("LOCATION_INVOICE", LocationInvoice.objects.filter(sent_date__gte=s, sent_date__lte=e + "~")),
        ("DEBIT_NOTE", DebitNote.objects.filter(sent_date__gte=s, sent_date__lte=e + "~")),
    ):
        for obj in qs:
            sent.append(
                {
                    "reportName": name(doc_type, obj),
                    "number": _number(obj),
                    "date": getattr(obj, "invoice_date", None) or getattr(obj, "date", None),
                    "description": _description(doc_type, obj),
                    "currency": _currency(doc_type, obj),
                    "amount": _amount(doc_type, obj),
                    "sentDate": obj.sent_date,
                    "dueDate": getattr(obj, "due_date", None),
                }
            )

    paid = []
    for doc_type, model, fk in (
        ("INVOICE", InvoicePayment, "invoice"),
        ("LOCATION_INVOICE", LocationInvoicePayment, "location_invoice"),
        ("DEBIT_NOTE", DebitNotePayment, "debit_note"),
    ):
        for p in model.objects.filter(payment_date__gte=s, payment_date__lte=e + "~").select_related(fk):
            obj = getattr(p, fk)
            paid.append(
                {
                    "reportName": name(doc_type, obj),
                    "number": _number(obj),
                    "description": _description(doc_type, obj),
                    "currency": _currency(doc_type, obj),
                    "paymentDate": p.payment_date,
                    "gross": float(p.gross_amount or 0),
                    "wht": float(p.wht_amount or 0),
                    "ncd": float(p.ncd_amount or 0),
                    "vatDeducted": float(p.vat_deducted or 0),
                    "bankCharges": float(p.bank_charges or 0),
                    "net": float(p.net_amount_received or 0),
                    "reference": p.reference,
                }
            )

    outstanding = []
    by_id = {
        "INVOICE": Invoice.objects.in_bulk(),
        "LOCATION_INVOICE": LocationInvoice.objects.in_bulk(),
        "DEBIT_NOTE": DebitNote.objects.in_bulk(),
    }
    for r in pending_payments(None, None, "sent"):
        obj = by_id[r["documentType"]].get(r["id"])
        outstanding.append({**r, "reportName": name(r["documentType"], obj) if obj else r["clientCode"]})

    summary = defaultdict(lambda: defaultdict(float))
    for r in sent:
        k = summary[(r["reportName"], r["currency"])]
        k["sentCount"] += 1
        k["sentAmount"] += r["amount"]
    for r in paid:
        k = summary[(r["reportName"], r["currency"])]
        k["paidGross"] += r["gross"]
        k["wht"] += r["wht"]
        k["ncd"] += r["ncd"]
        k["net"] += r["net"]
    for r in outstanding:
        k = summary[(r["reportName"], r["currency"])]
        k["outstanding"] += r["outstanding"]
        if (r["daysOverdue"] or 0) > 0:
            k["overdue"] += r["outstanding"]

    summary_rows = [
        {"reportName": n, "currency": cur, **{k: round(v, 2) for k, v in vals.items()}}
        for (n, cur), vals in sorted(summary.items())
    ]
    totals = defaultdict(lambda: defaultdict(float))
    for (_, cur), vals in summary.items():
        for k, v in vals.items():
            totals[cur][k] += v
    for cur, vals in sorted(totals.items()):
        summary_rows.append({"reportName": "TOTAL", "currency": cur, "_bold": True, **{k: round(v, 2) for k, v in vals.items()}})

    sent.sort(key=lambda r: (r["reportName"], r["sentDate"] or "", r["number"] or ""))
    paid.sort(key=lambda r: (r["reportName"], r["paymentDate"] or "", r["number"] or ""))
    outstanding.sort(key=lambda r: (r["reportName"] or "", -(r["daysOverdue"] or 0)))
    return {"start": s, "end": e, "summary": summary_rows, "sent": sent, "paid": paid, "outstanding": outstanding}


def workbook(data):
    period = f"{date.fromisoformat(data['start']):%d %b} - {date.fromisoformat(data['end']):%d %b %Y}"
    return build_workbook(
        [
            ("Summary", f"Weekly invoice report, {period}", [
                ("reportName", "Client", 22), ("currency", "Currency", 9),
                ("sentCount", "Sent (no.)", 10), ("sentAmount", "Sent amount", 16),
                ("paidGross", "Paid (gross)", 16), ("wht", "WHT", 14), ("ncd", "NCD", 14), ("net", "Net received", 16),
                ("outstanding", "Outstanding", 16), ("overdue", "Of which overdue", 16),
            ], data["summary"], ("sentAmount", "paidGross", "wht", "ncd", "net", "outstanding", "overdue")),
            ("Sent", f"Invoices sent, {period}", [
                ("reportName", "Client", 22), ("number", "Number", 22), ("date", "Date", 12),
                ("description", "Description", 40), ("currency", "Currency", 9), ("amount", "Amount", 16),
                ("sentDate", "Submitted", 12), ("dueDate", "Due", 12),
            ], data["sent"], ("amount",)),
            ("Paid", f"Payments received, {period}", [
                ("reportName", "Client", 22), ("number", "Number", 22), ("description", "Description", 36),
                ("currency", "Currency", 9), ("paymentDate", "Paid on", 12), ("gross", "Gross", 16),
                ("wht", "WHT", 14), ("ncd", "NCD", 14), ("vatDeducted", "VAT deducted", 14),
                ("bankCharges", "Bank charges", 12), ("net", "Net", 16), ("reference", "Reference", 20),
            ], data["paid"], ("gross", "wht", "ncd", "vatDeducted", "bankCharges", "net")),
            ("Outstanding", f"Outstanding (sent, unpaid) as of {today():%d %b %Y}", [
                ("reportName", "Client", 22), ("number", "Number", 22), ("date", "Date", 12),
                ("description", "Description", 36), ("currency", "Currency", 9), ("amountDue", "Amount due", 16),
                ("received", "Received", 14), ("outstanding", "Outstanding", 16), ("sentDate", "Submitted", 12),
                ("dueDate", "Due", 12), ("daysOverdue", "Days overdue", 10), ("aging", "Aging", 12),
            ], data["outstanding"], ("amountDue", "received", "outstanding")),
        ]
    )


def file_name(data):
    return f"Weekly_Invoice_Report_{data['start'].replace('-', '')}_{data['end'].replace('-', '')}.xlsx"


def body_text(data):
    lines = [f"Weekly invoice report for {data['start']} to {data['end']}.", ""]
    for r in data["summary"]:
        if r["reportName"] != "TOTAL":
            continue
        lines.append(
            f"{r['currency']}: sent {int(r.get('sentCount', 0))} ({money(r.get('sentAmount', 0))}), "
            f"received {money(r.get('net', 0))} net, outstanding {money(r.get('outstanding', 0))} "
            f"(overdue {money(r.get('overdue', 0))})."
        )
    lines += ["", "Details are in the attached workbook."]
    return "\n".join(lines)


def send_weekly_report(start=None, end=None, recipients=None):
    if start is None:
        start, end = last_week()
    data = build(start, end)
    if recipients is None:
        a = AutomationSettings.objects.filter(id=1).first()
        recipients = list(a.weekly_report_recipients or []) if a else []
    ok, err = send_email(
        document_type="WEEKLY_REPORT",
        to=recipients,
        subject=f"Weekly invoice report {start:%d %b} - {end:%d %b %Y}",
        body=body_text(data),
        attachments=[(file_name(data), XLSX, workbook(data))],
    )
    return {"status": "SENT" if ok else "FAILED", "error": err, "start": data["start"], "end": data["end"]}
