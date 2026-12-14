"""
Cash forecast: when the money still owed is likely to arrive.

Expected date = due date + the client's average payment delay (days paid
after the due date, from the last 12 months of payments). Documents with no
due date use their date + payment terms + delay. Anything whose expected
date has already passed is shown as "overdue / late".
"""
from collections import defaultdict
from datetime import date, timedelta
from statistics import mean

from api.lib.tracking import pending_payments, today
from api.models import Client, Invoice, InvoicePayment, LocationInvoice, LocationInvoicePayment


def _parse(d):
    try:
        return date.fromisoformat(str(d)[:10]) if d else None
    except ValueError:
        return None


def client_delays(since: date):
    """{client_id: (avg_days_late, samples)} from payments made since `since`."""
    samples = defaultdict(list)
    for model, fk, parent in (
        (InvoicePayment, "invoice", Invoice),
        (LocationInvoicePayment, "location_invoice", LocationInvoice),
    ):
        rows = model.objects.filter(payment_date__gte=since.isoformat()).values(
            "payment_date", f"{fk}__due_date", f"{fk}__client_id"
        )
        for r in rows:
            due, paid = _parse(r[f"{fk}__due_date"]), _parse(r["payment_date"])
            if due and paid:
                samples[r[f"{fk}__client_id"]].append(max(-30, min(365, (paid - due).days)))
    return {cid: (round(mean(v)), len(v)) for cid, v in samples.items()}


def forecast(weeks: int = 12, client_id=None, currency=None):
    t = today()
    start = t - timedelta(days=t.weekday())  # Monday this week
    delays = client_delays(t - timedelta(days=365))
    terms = {c.id: c.payment_terms_days for c in Client.objects.all()}

    buckets = [defaultdict(float) for _ in range(weeks)]
    counts = [0] * weeks
    late, beyond, unknown = defaultdict(float), defaultdict(float), defaultdict(float)
    for r in pending_payments(client_id, currency, "all"):
        delay = delays.get(r["clientId"], (0, 0))[0]
        due = _parse(r["dueDate"])
        if due is None:
            base = _parse(r["date"])
            due = base + timedelta(days=terms.get(r["clientId"], 15)) if base else None
        if due is None:
            unknown[r["currency"]] += r["outstanding"]
            continue
        expected = due + timedelta(days=delay)
        if expected < t:
            late[r["currency"]] += r["outstanding"]
            continue
        idx = (expected - start).days // 7
        if idx >= weeks:
            beyond[r["currency"]] += r["outstanding"]
            continue
        buckets[idx][r["currency"]] += r["outstanding"]
        counts[idx] += 1

    clients = {c.id: c for c in Client.objects.all()}
    r2 = lambda d: {k: round(v, 2) for k, v in d.items()}  # noqa: E731
    return {
        "asOf": t.isoformat(),
        "weeks": [
            {
                "weekStart": (start + timedelta(weeks=i)).isoformat(),
                "weekEnd": (start + timedelta(weeks=i, days=6)).isoformat(),
                "totals": r2(b),
                "count": counts[i],
            }
            for i, b in enumerate(buckets)
        ],
        "late": r2(late),
        "beyond": r2(beyond),
        "unknownDate": r2(unknown),
        "clientDelays": sorted(
            [
                {
                    "clientId": cid,
                    "clientCode": clients[cid].code if cid in clients else None,
                    "avgDaysLate": d,
                    "payments": n,
                }
                for cid, (d, n) in delays.items()
            ],
            key=lambda x: -x["avgDaysLate"],
        ),
    }
