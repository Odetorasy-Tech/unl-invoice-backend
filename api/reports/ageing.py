"""
Ageing: what each client owes, by how long it is overdue, per currency.

- Internal view and Excel download for all clients (or one).
- Statement of account per client (PDF + Excel), emailed to the client's
  statement / vendor-services addresses (Settings -> Clients -> Email), which
  are separate from the invoice addresses. Uses the STATEMENT email template.
Rows come from tracking.pending_payments, so pro formas are never included.
"""
from collections import defaultdict
from decimal import Decimal

from api.lib import templating
from api.lib.document_email import get_template
from api.lib.tracking import pending_payments, today
from api.lib.xlsx_report import build_workbook
from api.models import Client, ClientEmailSettings, EmailSettings
from api.pdf.jspdf import C, Doc, auto_table
from api.pdf.letterhead import DEFAULT_LAYOUT, MARGIN_X, PAGE_WIDTH, decorate_pages, table_margin

from .common import money, per_currency, send_email, sender_values

BUCKETS = ["Not due", "1-30 days", "31-60 days", "61-90 days", "Over 90 days", "No due date"]

DETAIL_COLUMNS = [
    ("clientName", "Client", 28),
    ("number", "Invoice / Debit note", 22),
    ("date", "Date", 12),
    ("description", "Description", 40),
    ("currency", "Currency", 9),
    ("amountDue", "Amount due", 16),
    ("received", "Received", 16),
    ("outstanding", "Outstanding", 16),
    ("sentDate", "Submitted", 12),
    ("dueDate", "Due date", 12),
    ("daysOverdue", "Days overdue", 12),
    ("aging", "Ageing", 14),
]
SUMMARY_COLUMNS = [("clientName", "Client", 30), ("currency", "Currency", 9)] + [
    (b, b, 15) for b in BUCKETS
] + [("total", "Total", 17)]


def rows(client_id=None, stage="sent"):
    """Unpaid documents with an outstanding balance. stage: "sent" (submitted to the client) or "all"."""
    return [r for r in pending_payments(client_id, None, stage) if r["outstanding"] > 0.005]


def summary(data):
    """[{clientId, clientName, currency, <bucket>: amount, total, count}] sorted by client, currency."""
    by = defaultdict(lambda: {**{b: 0.0 for b in BUCKETS}, "total": 0.0, "count": 0})
    names = {}
    for r in data:
        key = (r["clientId"], r["currency"])
        names[r["clientId"]] = r["clientName"]
        s = by[key]
        s[r["aging"]] = s.get(r["aging"], 0.0) + r["outstanding"]
        s["total"] += r["outstanding"]
        s["count"] += 1
    out = [
        {"clientId": cid, "clientName": names.get(cid) or "?", "currency": cur,
         **{k: round(v, 2) if isinstance(v, float) else v for k, v in s.items()}}
        for (cid, cur), s in by.items()
    ]
    out.sort(key=lambda x: (x["clientName"], x["currency"]))
    return out


def grand_totals(summ):
    """Per currency: bucket totals across all clients."""
    by = defaultdict(lambda: {**{b: 0.0 for b in BUCKETS}, "total": 0.0, "count": 0})
    for s in summ:
        g = by[s["currency"]]
        for k in [*BUCKETS, "total", "count"]:
            g[k] += s[k]
    return {cur: {k: round(v, 2) if isinstance(v, float) else v for k, v in g.items()} for cur, g in by.items()}


def excel(data, title):
    summ = summary(data)
    totals_rows = [
        {"clientName": "TOTAL", "currency": cur, **g, "_bold": True} for cur, g in sorted(grand_totals(summ).items())
    ]
    return build_workbook(
        [
            ("Summary", f"{title} - as at {today():%d %b %Y}", SUMMARY_COLUMNS, summ + totals_rows, (*BUCKETS, "total")),
            ("Detail", f"{title} - invoices", DETAIL_COLUMNS, data, ("amountDue", "received", "outstanding")),
        ]
    )


# ---------------------------------------------------------------- statement of account (per client)


def statement_pdf(client: Client, data) -> bytes:
    doc = Doc("portrait", "a4")
    layout = DEFAULT_LAYOUT
    y = 45
    doc.set_font("times", "bold")
    doc.set_font_size(14)
    doc.text("STATEMENT OF ACCOUNT", PAGE_WIDTH / 2, y, "center")
    y += 9
    doc.set_font("helvetica", "normal")
    doc.set_font_size(10)
    doc.text(f"Client: {client.name}", MARGIN_X, y)
    doc.text(f"As at: {today():%d %B %Y}", PAGE_WIDTH - MARGIN_X, y, "right")
    y += 8

    by_cur = defaultdict(list)
    for r in data:
        by_cur[r["currency"]].append(r)
    for cur in sorted(by_cur):
        items = sorted(by_cur[cur], key=lambda r: (r["date"] or "", r["number"] or ""))
        doc.set_font("helvetica", "bold")
        doc.set_font_size(11)
        doc.text(f"{cur} invoices", MARGIN_X, y)
        y += 3
        body = [
            [r["number"] or "", r["date"] or "", r["dueDate"] or "-", str(r["daysOverdue"] or 0),
             C(money(r["amountDue"]), halign="right"), C(money(r["received"]), halign="right"),
             C(money(r["outstanding"]), halign="right")]
            for r in items
        ]
        total = sum(Decimal(str(r["outstanding"])) for r in items)
        body.append([C("Total outstanding", colSpan=6, fontStyle="bold"), C(money(total), halign="right", fontStyle="bold")])
        y = auto_table(
            doc, start_y=y, margin=table_margin(doc, layout),
            head=[["Invoice", "Date", "Due date", "Days late", f"Amount ({cur})", "Received", "Outstanding"]],
            body=body,
            styles={"font": "helvetica", "fontSize": 8.5, "cellPadding": 1.4, "lineWidth": 0.2},
            head_styles={"fillColor": (31, 56, 100), "textColor": (255, 255, 255), "fontStyle": "bold"},
            column_styles={0: {"cellWidth": 40}, 1: {"cellWidth": 20}, 2: {"cellWidth": 20},
                           3: {"cellWidth": 16, "halign": "center"}},
        ) + 5
        # ageing line for this currency
        buckets = defaultdict(float)
        for r in items:
            buckets[r["aging"]] += r["outstanding"]
        y = auto_table(
            doc, start_y=y, margin=table_margin(doc, layout),
            head=[[b for b in BUCKETS if b != "No due date"] + ["Total"]],
            body=[[C(money(buckets.get(b, 0.0)), halign="right") for b in BUCKETS if b != "No due date"]
                  + [C(money(total), halign="right", fontStyle="bold")]],
            styles={"font": "helvetica", "fontSize": 8.5, "cellPadding": 1.4, "lineWidth": 0.2},
            head_styles={"fillColor": (230, 230, 230), "fontStyle": "bold", "halign": "center"},
        ) + 9

    if not data:
        doc.text("Nothing is outstanding. Thank you.", MARGIN_X, y)
    decorate_pages(doc, layout)
    return doc.output()


def recipients(client_id):
    """Statement addresses; falls back to the invoice addresses when none are set."""
    ces = ClientEmailSettings.objects.filter(client_id=client_id).first()
    s = EmailSettings.objects.filter(id=1).first()
    general_cc = list(s.general_cc or []) if s else []
    if ces and ces.statement_to_emails:
        return list(ces.statement_to_emails), general_cc + list(ces.statement_cc_emails or [])
    to = list(ces.to_emails or []) if ces else []
    return to, general_cc + (list(ces.cc_emails or []) if ces else [])


def build_email(client: Client, data, user=None):
    totals = defaultdict(float)
    overdue = defaultdict(float)
    for r in data:
        totals[r["currency"]] += r["outstanding"]
        if (r["daysOverdue"] or 0) > 0:
            overdue[r["currency"]] += r["outstanding"]
    values = {
        "clientName": client.name,
        "clientCode": client.code,
        "asOf": today().strftime("%d %b %Y"),
        "totalOutstanding": per_currency(totals),
        "totalOverdue": per_currency(overdue),
        "count": len(data),
        **sender_values(user),
    }
    tpl = get_template("STATEMENT", client.id)  # the client's own; never the default
    subject = templating.render(tpl.subject, values) if tpl else ""
    body = templating.render(tpl.body, values) if tpl else ""
    to, cc = recipients(client.id)
    stamp = today().strftime("%Y%m%d")
    return {
        "to": to,
        "cc": cc,
        "subject": subject,
        "body": body,
        "noTemplate": tpl is None,
        "attachments": [
            (f"Statement_{client.code}_{stamp}.pdf", "application/pdf", statement_pdf(client, data)),
            (f"Statement_{client.code}_{stamp}.xlsx",
             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             excel(data, f"Statement of account - {client.name}")),
        ],
    }


def send_statements(client_ids, user=None) -> list:
    results = []
    for client in Client.objects.filter(id__in=client_ids).order_by("name"):
        data = rows(client.id, "sent")
        if not data:
            results.append({"clientId": client.id, "clientName": client.name, "ok": False,
                            "message": "Nothing outstanding, so no statement was sent."})
            continue
        e = build_email(client, data, user)
        if e["noTemplate"]:
            from api.lib.document_email import missing_template_message

            results.append({"clientId": client.id, "clientName": client.name, "ok": False,
                            "message": missing_template_message("STATEMENT", client)})
            continue
        if not e["to"]:
            results.append({"clientId": client.id, "clientName": client.name, "ok": False,
                            "message": "No statement email address. Add one in Settings > Clients > Email."})
            continue
        ok, err = send_email(document_type="STATEMENT", to=e["to"], cc=e["cc"], subject=e["subject"],
                             body=e["body"], attachments=e["attachments"], client_id=client.id,
                             document_ids=[r["id"] for r in data])
        results.append({"clientId": client.id, "clientName": client.name, "ok": ok,
                        "message": "Sent to " + ", ".join(e["to"]) if ok else f"Not sent: {err}"})
    return results
