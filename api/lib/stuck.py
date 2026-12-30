"""
Stuck documents: everything waiting at one step for longer than it should.

Steps (days are set in Settings > Automations, defaults below):
  wcc_no_se         WCC with no SE yet (and not covered by excess)       since the WCC was created
  se_not_invoiced   SE with no invoice yet                               since the SE date (or recorded)
  invoice_not_sent  Invoice or location invoice not sent to the client  since its invoice date
  rejected          Rejected by the client and not resubmitted         since the rejection
  sent_not_in_sap   Sent but not in SAP yet                              since it was sent
  overdue           Unpaid past its due date                             days past due
"""
from datetime import date

from api.lib.tracking import _clients, _description, pending_payments, today
from api.models import AutomationSettings, Invoice, LocationInvoice, ServiceEntry, Wcc, WccExcessApplication

STEPS = {
    "wcc_no_se": ("WCCs with no SE", 14),
    "se_not_invoiced": ("SEs not invoiced", 7),
    "invoice_not_sent": ("Invoices not sent to the client", 3),
    "rejected": ("Rejected and not resubmitted", 3),
    "sent_not_in_sap": ("Sent but not in SAP", 7),
    "overdue": ("Overdue for payment", 1),
}
LINKS = {"INVOICE": "/invoices/{}", "LOCATION_INVOICE": "/location-invoices/{}", "DEBIT_NOTE": "/debit-notes/{}",
         "WCC": "/wcc/{}", "SE": "/reconcile?se={}"}


def thresholds() -> dict:
    a = AutomationSettings.objects.filter(id=1).first()
    saved = (getattr(a, "stuck_days", None) or {}) if a else {}
    return {k: int(saved.get(k, d)) for k, (_, d) in STEPS.items()}


def _d(v):
    if v is None:
        return None
    if isinstance(v, date):
        return v if not hasattr(v, "date") else v.date()
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _rejected(doc) -> bool:
    from api.sap.service import is_rejected

    return is_rejected(doc)


def build(client_id=None, days: dict | None = None) -> dict:
    t = today()
    days = days or thresholds()
    clients = _clients()
    groups = {k: [] for k in STEPS}

    def add(step, kind, obj_id, number, client, since, what, amount=None, currency=None, action=None):
        age = (t - since).days if since else None
        if age is None or age < days[step]:
            return
        groups[step].append({
            "kind": kind, "id": obj_id, "number": number, "clientId": getattr(client, "id", None),
            "clientName": getattr(client, "name", "") or "", "since": since.isoformat(), "days": age,
            "description": what, "amount": float(amount) if amount is not None else None, "currency": currency,
            "link": LINKS[kind].format(obj_id if kind != "SE" else number), "action": action,
        })

    # WCCs with no SE
    covered = set(WccExcessApplication.objects.values_list("to_wcc_id", flat=True))
    with_se = set(ServiceEntry.objects.exclude(wcc_id=None).values_list("wcc_id", flat=True))
    wccs = Wcc.objects.all() if not client_id else Wcc.objects.filter(client_id=client_id)
    for w in wccs:
        if w.id in with_se or w.id in covered or (w.service_entry_number or "").strip():
            continue
        cur = "USD" if w.total_usd else "NGN" if w.total_ngn else None
        add("wcc_no_se", "WCC", w.id, w.wcc_number, clients.get(w.client_id), _d(w.created_at),
            w.job_description or w.well_name or "", w.total_usd or w.total_ngn, cur, "add_se")

    # SEs not invoiced
    from api.lib import service_entries as se_lib

    ses = ServiceEntry.objects.all() if not client_id else ServiceEntry.objects.filter(client_id=client_id)
    ses = list(ses)
    billed = se_lib.invoices_by_se([s.se_number for s in ses])
    for s in ses:
        if billed.get(s.se_number):
            continue
        cur = "USD" if s.amount_usd else "NGN" if s.amount_ngn else None
        add("se_not_invoiced", "SE", s.id, s.se_number, clients.get(s.client_id), _d(s.se_date) or _d(s.created_at),
            f"PO {s.po_number}" if s.po_number else "", s.amount_usd or s.amount_ngn, cur, "create_invoice")

    # invoices: not sent / rejected / not in SAP
    for model, kind in ((Invoice, "INVOICE"), (LocationInvoice, "LOCATION_INVOICE")):
        qs = model.objects.filter(paid=False)
        if model is Invoice:
            qs = qs.filter(is_proforma=False)
        if client_id:
            qs = qs.filter(client_id=client_id)
        for inv in qs:
            client = clients.get(inv.client_id)
            what = _description(kind, inv)
            if _rejected(inv):
                add("rejected", kind, inv.id, inv.invoice_number, client, _d(inv.rejected_date), what,
                    inv.total, inv.currency, "resubmit")
            elif not inv.sent_date:
                add("invoice_not_sent", kind, inv.id, inv.invoice_number, client, _d(inv.invoice_date), what,
                    inv.total, inv.currency, "mark_sent")
            elif not inv.posted:
                add("sent_not_in_sap", kind, inv.id, inv.invoice_number, client, _d(inv.sent_date), what,
                    inv.total, inv.currency, "send_to_sap")

    # overdue
    for r in pending_payments(client_id, None, "sent"):
        if (r["daysOverdue"] or 0) <= 0 or r["outstanding"] <= 0.005:
            continue
        due = _d(r["dueDate"])
        if due is None:
            continue
        age = (t - due).days
        if age < days["overdue"]:
            continue
        groups["overdue"].append({
            "kind": r["documentType"], "id": r["id"], "number": r["number"], "clientId": r["clientId"],
            "clientName": r["clientName"] or "", "since": due.isoformat(), "days": age, "description": r["description"],
            "amount": r["outstanding"], "currency": r["currency"],
            "link": LINKS[r["documentType"]].format(r["id"]), "action": "receive_payment",
        })

    for rows in groups.values():
        rows.sort(key=lambda r: -r["days"])
    return {
        "asAt": t.isoformat(),
        "steps": [{"key": k, "label": label, "days": days[k], "count": len(groups[k]), "rows": groups[k]}
                  for k, (label, _) in STEPS.items()],
    }
