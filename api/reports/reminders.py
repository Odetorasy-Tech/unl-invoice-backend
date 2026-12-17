"""
Overdue reminders: one email per client listing every invoice/debit note
that was sent to them and is past its due date, with an Excel statement.

Sent only for clients with reminders switched on (Settings -> Clients ->
Email) and at least one "To" address. Uses the REMINDER email template
(per client if one exists, else the default).
"""
from collections import defaultdict

from api.lib import templating
from api.lib.document_email import get_template, suggested_recipients
from api.lib.tracking import pending_payments, today
from api.lib.xlsx_report import build_report
from api.models import AutomationSettings, Client, ClientEmailSettings

from .common import money, per_currency, send_email, sender_values

COLUMNS = [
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
]


def _min_days():
    a = AutomationSettings.objects.filter(id=1).first()
    return a.reminder_min_days_overdue if a else 1


def overdue_by_client(client_id=None, min_days=None):
    min_days = _min_days() if min_days is None else min_days
    out = defaultdict(list)
    for r in pending_payments(client_id, None, "sent"):
        if (r["daysOverdue"] or 0) >= min_days and r["outstanding"] > 0.005:
            out[r["clientId"]].append(r)
    return out


def build(client: Client, rows, user=None):
    """Returns dict(to, cc, subject, body, attachment) for one client."""
    totals = defaultdict(float)
    for r in rows:
        totals[r["currency"]] += r["outstanding"]
    lines = "\n".join(
        f"- {r['number']} dated {r['date']}, due {r['dueDate']} ({r['daysOverdue']} days overdue): "
        f"{r['currency']} {money(r['outstanding'])}"
        for r in rows
    )
    values = {
        "clientName": client.name,
        "clientCode": client.code,
        "overdueList": lines,
        "totalOverdue": per_currency(totals),
        "count": len(rows),
        "asOf": today().strftime("%d %b %Y"),
        **sender_values(user),
    }
    tpl = get_template("REMINDER", client.id)  # the client's own; never the default
    subject = templating.render(tpl.subject, values) if tpl else ""
    body = templating.render(tpl.body, values) if tpl else ""
    to, cc = suggested_recipients(client.id, "client")
    stamp = today().strftime("%Y%m%d")
    xlsx = build_report(f"Statement of overdue invoices - {client.name}", COLUMNS, rows,
                        money_keys=("amountDue", "received", "outstanding"))
    return {
        "to": to,
        "cc": cc,
        "subject": subject,
        "body": body,
        "noTemplate": tpl is None,
        "attachment": (f"Overdue_Statement_{client.code}_{stamp}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", xlsx),
        "rows": rows,
        "totals": {k: round(v, 2) for k, v in totals.items()},
    }


def preview(min_days=None):
    """Who would get a reminder now, and for what."""
    enabled = {c.client_id: c for c in ClientEmailSettings.objects.all()}
    clients = {c.id: c for c in Client.objects.all()}
    out = []
    for cid, rows in overdue_by_client(None, min_days).items():
        client = clients.get(cid)
        if not client:
            continue
        ces = enabled.get(cid)
        b = build(client, rows)
        out.append(
            {
                "clientId": cid,
                "clientCode": client.code,
                "clientName": client.name,
                "enabled": bool(ces.reminders_enabled) if ces else True,
                "to": b["to"],
                "cc": b["cc"],
                "subject": b["subject"],
                "body": b["body"],
                "noTemplate": b["noTemplate"],
                "count": len(rows),
                "totals": b["totals"],
                "rows": rows,
            }
        )
    out.sort(key=lambda r: r["clientCode"] or "")
    return out


def send_reminders(client_ids=None, user=None, min_days=None):
    """client_ids=None: every enabled client (the scheduled run)."""
    enabled = {c.client_id: c for c in ClientEmailSettings.objects.all()}
    clients = {c.id: c for c in Client.objects.all()}
    results = []
    for cid, rows in overdue_by_client(None, min_days).items():
        if client_ids is not None and cid not in client_ids:
            continue
        ces = enabled.get(cid)
        if client_ids is None and ces and not ces.reminders_enabled:
            continue
        client = clients.get(cid)
        if not client:
            continue
        b = build(client, rows, user)
        if b["noTemplate"]:
            from api.lib.document_email import missing_template_message

            results.append({"clientCode": client.code, "status": "SKIPPED",
                            "error": missing_template_message("REMINDER", client)})
            continue
        if not b["to"]:
            results.append({"clientCode": client.code, "status": "SKIPPED", "error": "No 'To' address for this client"})
            continue
        ok, err = send_email(
            document_type="REMINDER", to=b["to"], cc=b["cc"], subject=b["subject"], body=b["body"],
            attachments=[b["attachment"]], client_id=cid,
            document_ids=[f"{r['documentType']}:{r['id']}" for r in rows],
        )
        results.append({"clientCode": client.code, "status": "SENT" if ok else "FAILED", "error": err, "count": len(rows)})
    return results
