"""
The dashboard in one request, worked out in the database: what is outstanding and overdue, what
came in this month, what needs someone's attention, six months of invoiced vs collected, and the
latest documents with their stage. The page no longer loads every invoice to add them up.
"""
from datetime import date

from django.db.models import Count, F, Q, Sum
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib.serial import num
from api.models import DebitNote, EmailApproval, Invoice, LocationInvoice, Receipt

CURRENCIES = ("NGN", "USD")


def _by_currency(rows, amount_key="amount", count_key="count"):
    out = {c: {"amount": 0.0, "count": 0} for c in CURRENCIES}
    for r in rows:
        cur = r.get("currency") or "NGN"
        slot = out.setdefault(cur, {"amount": 0.0, "count": 0})
        slot["amount"] += num(r.get(amount_key)) or 0.0
        slot["count"] += r.get(count_key) or 0
    return out


def _merge(*parts):
    out = {}
    for part in parts:
        for cur, v in part.items():
            slot = out.setdefault(cur, {"amount": 0.0, "count": 0})
            slot["amount"] = round(slot["amount"] + v["amount"], 2)
            slot["count"] += v["count"]
    return out


def _sum(qs, amount_field):
    return _by_currency(qs.values("currency").annotate(amount=Sum(amount_field), count=Count("id")))


def _still_rejected():
    """Rejected and not resubmitted since: can't be posted."""
    return Q(rejected_date__isnull=False) & (Q(resubmitted_date__isnull=True) | Q(resubmitted_date__lt=F("rejected_date")))


def _month_start(d: date, back: int) -> date:
    y, m = d.year, d.month - back
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def stage(obj) -> str:
    if obj.paid:
        return "PAID"
    if getattr(obj, "payment_advice_number", None):
        return "ADVICE"
    if getattr(obj, "sap_send_state", None) == "UNCERTAIN":
        return "CHECK_SAP"
    rej, res = getattr(obj, "rejected_date", None), getattr(obj, "resubmitted_date", None)
    if rej and (not res or res < rej):
        return "REJECTED"
    if getattr(obj, "sent_date", None):
        return "SENT"
    if getattr(obj, "posted", False):
        return "POSTED"
    return "RAISED"


@api_view(["GET"])
def dashboard(request):
    from django.utils import timezone

    today = timezone.localdate()
    inv = Invoice.objects.all()  # pro formas are not receivables
    loc = LocationInvoice.objects.all()
    dn = DebitNote.objects.all()

    unpaid_inv, unpaid_loc, unpaid_dn = inv.filter(paid=False), loc.filter(paid=False), dn.filter(paid=False)
    outstanding = _merge(_sum(unpaid_inv, "total"), _sum(unpaid_loc, "total"), _sum(unpaid_dn, "amount"))
    overdue = _merge(
        _sum(unpaid_inv.filter(due_date__lt=today), "total"),
        _sum(unpaid_loc.filter(due_date__lt=today), "total"),
    )
    month_start = today.replace(day=1)
    receipts = Receipt.objects.exclude(status="CANCELLED")
    collected = _sum(receipts.filter(received_date__gte=month_start, received_date__lte=today), "amount")

    try:
        from api.reports.wcc_pending import wcc_pending  # same rule as the "WCCs to invoice" report
        wccs_ready = len(wcc_pending(None))
    except Exception:  # noqa: BLE001 - the dashboard still opens without this one count
        wccs_ready = None

    pending = EmailApproval.objects.filter(status="PENDING")
    attention = {
        "checkSap": inv.filter(sap_send_state="UNCERTAIN").count() + loc.filter(sap_send_state="UNCERTAIN").count(),
        "readyToSend": inv.filter(posted=True, sent_date__isnull=True, paid=False).count()
        + loc.filter(posted=True, sent_date__isnull=True, paid=False).count(),
        "rejected": inv.filter(_still_rejected(), paid=False).count() + loc.filter(_still_rejected(), paid=False).count(),
        "wccsReadyToInvoice": wccs_ready,
        "approvalsWaiting": pending.count(),
        "approvalsForMe": pending.filter(approver_user_id=str(request.user.id)).count(),
    }

    months = []
    for back in range(5, -1, -1):
        start = _month_start(today, back)
        end = _month_start(today, back - 1) if back else None
        rng = Q(invoice_date__gte=start) & (Q(invoice_date__lt=end) if end else Q())
        rec = Q(received_date__gte=start) & (Q(received_date__lt=end) if end else Q())
        invoiced = _merge(_sum(inv.filter(rng), "total"), _sum(loc.filter(rng), "total"))
        months.append({
            "month": start.isoformat()[:7],
            "invoiced": {c: invoiced.get(c, {"amount": 0})["amount"] for c in CURRENCIES},
            "collected": {c: round(v["amount"], 2) for c, v in _sum(receipts.filter(rec), "amount").items() if c in CURRENCIES},
        })

    recent = []
    for obj in list(inv.select_related("client").order_by("-created_at")[:6]):
        recent.append({"kind": "INVOICE", "id": obj.id, "number": obj.invoice_number,
                       "client": getattr(obj.client, "code", "") if obj.client_id else "",
                       "ref": obj.se_number or obj.po_number or obj.rig_well_name or "", "currency": obj.currency,
                       "total": num(obj.total), "stage": stage(obj), "createdAt": obj.created_at.isoformat()})
    for obj in list(loc.select_related("client").order_by("-created_at")[:6]):
        recent.append({"kind": "LOCATION_INVOICE", "id": obj.id, "number": obj.invoice_number,
                       "client": (getattr(obj.client, "code", "") if obj.client_id else "") or obj.client_name or "", "ref": obj.se_number or obj.location_name or "",
                       "currency": obj.currency, "total": num(obj.total), "stage": stage(obj),
                       "createdAt": obj.created_at.isoformat()})
    recent.sort(key=lambda r: r["createdAt"], reverse=True)

    return Response({
        "today": today.isoformat(),
        "outstanding": outstanding,
        "overdue": overdue,
        "collectedThisMonth": collected,
        "attention": attention,
        "months": months,
        "recent": recent[:6],
    })
