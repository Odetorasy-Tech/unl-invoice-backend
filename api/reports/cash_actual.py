"""
Cash expected vs received, for any period.

Expected  = every sent invoice, location invoice and debit note falling due in the period, less anything
            settled on it before the period started. A document without a due date (debit notes, older
            invoices) is due on its date + the client's payment terms; those rows are marked "estimated".
Received  = what was knocked off on those same documents during the period (Receive Payment only).
Gap       = expected - received: the documents still open at the end of the period, and how much.
Also shown: money collected in the period on documents due earlier (arrears) or later (paid early),
and how many days late each client paid on average.

Amounts settled are gross (what the invoice is cleared by, VAT/WHT/NCD deductions included); the cash
column is the net amount that reached the bank.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from api.lib.tracking import _clients, _description, _rows, today
from api.lib.xlsx_report import build_workbook
from api.models import DebitNote, DebitNotePayment, InvoicePayment, LocationInvoicePayment
from api.sap.service import is_rejected

from . import kit

ZERO = Decimal("0")
PAYMENTS = {
    "INVOICE": (InvoicePayment, "invoice_id"),
    "LOCATION_INVOICE": (LocationInvoicePayment, "location_invoice_id"),
    "DEBIT_NOTE": (DebitNotePayment, "debit_note_id"),
}
LINKS = {"INVOICE": "/invoices/{}", "LOCATION_INVOICE": "/location-invoices/{}", "DEBIT_NOTE": "/debit-notes/{}"}


def _d(v):
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _f(v):
    return round(float(v or 0), 2)


def _documents(client_id=None):
    """(doc_type, obj, client, currency, amount, due, estimated) for every sent, not-rejected document."""
    clients = _clients()
    terms = {cid: (c.payment_terms_days if c and c.payment_terms_days is not None else 30) for cid, c in clients.items()}
    out = [(d, o, c, cur, amt) for d, o, c, cur, amt in _rows(client_id, None)]
    dns = DebitNote.objects.all()
    if client_id:
        dns = dns.filter(client_id=client_id)
    out += [("DEBIT_NOTE", n, clients.get(n.client_id), n.currency, n.amount) for n in dns]
    for doc_type, obj, client, cur, amount in out:
        if not obj.sent_date or is_rejected(obj):
            continue
        due = _d(getattr(obj, "due_date", None))
        estimated = False
        if due is None:
            base = _d(getattr(obj, "invoice_date", None) or getattr(obj, "date", None))
            if base is None:
                continue
            due, estimated = base + timedelta(days=terms.get(obj.client_id, 30)), True
        yield doc_type, obj, client, cur, amount or ZERO, due, estimated


def _payments(ids_by_type, end: date):
    """{(doc_type, id): [(payment_date, gross, net)]} for knock-off lines up to `end`."""
    out = defaultdict(list)
    for doc_type, ids in ids_by_type.items():
        if not ids:
            continue
        model, fk = PAYMENTS[doc_type]
        for p in model.objects.filter(**{f"{fk}__in": ids}, receipt_id__isnull=False).values(
                fk, "payment_date", "gross_amount", "net_amount_received"):
            pd = _d(p["payment_date"])
            if pd and pd <= end:
                out[(doc_type, p[fk])].append((pd, p["gross_amount"] or ZERO, p["net_amount_received"] or ZERO))
    return out


def build(start: date, end: date, client_id=None) -> dict:
    if end < start:
        start, end = end, start
    docs = list(_documents(client_id))
    ids = defaultdict(list)
    for doc_type, obj, *_ in docs:
        ids[doc_type].append(obj.id)
    pays = _payments(ids, end)

    expected_rows, other_rows = [], []
    clients = defaultdict(lambda: defaultdict(lambda: {
        "expected": 0.0, "received": 0.0, "cash": 0.0, "gap": 0.0, "count": 0, "open": 0,
        "arrears": 0.0, "early": 0.0, "lateDays": 0.0, "lateWeight": 0.0}))
    names = {}
    for doc_type, obj, client, cur, amount, due, estimated in docs:
        lines = pays.get((doc_type, obj.id), [])
        before = sum((g for pd, g, _ in lines if pd < start), ZERO)
        during = [(pd, g, n) for pd, g, n in lines if start <= pd <= end]
        got, cash = sum((g for _, g, _ in during), ZERO), sum((n for _, _, n in during), ZERO)
        cid = obj.client_id
        names[cid] = client.name if client else "?"
        c = clients[cid][cur]
        for pd, g, _ in during:  # days late, weighted by amount
            c["lateDays"] += float(g) * (pd - due).days
            c["lateWeight"] += float(g)
        base = {
            "documentType": doc_type, "id": obj.id,
            "number": getattr(obj, "invoice_number", None) or getattr(obj, "debit_note_number", None),
            "clientId": cid, "clientName": names[cid], "clientCode": client.code if client else "",
            "description": _description(doc_type, obj), "currency": cur,
            "dueDate": due.isoformat(), "dueEstimated": estimated, "amount": _f(amount),
            "link": LINKS[doc_type].format(obj.id),
        }
        if start <= due <= end:
            exp = amount - before
            if exp <= Decimal("0.005"):
                continue  # settled before the period began: nothing was expected in it
            gap = max(exp - got, ZERO)
            last = max((pd for pd, *_ in during), default=None)
            expected_rows.append({**base, "expected": _f(exp), "received": _f(got), "cash": _f(cash), "gap": _f(gap),
                                  "lastPayment": last.isoformat() if last else None,
                                  "status": "Paid" if gap <= Decimal("0.005") else ("Part paid" if got > 0 else "Not paid")})
            c["expected"] += float(exp)
            c["received"] += float(got)
            c["cash"] += float(cash)
            c["gap"] += float(gap)
            c["count"] += 1
            c["open"] += 1 if gap > Decimal("0.005") else 0
        elif during:
            kind = "arrears" if due < start else "early"
            c[kind] += float(got)
            other_rows.append({**base, "received": _f(got), "cash": _f(cash),
                               "kind": "Due earlier (arrears)" if kind == "arrears" else "Paid before due"})

    summary = []
    for cid, by_cur in clients.items():
        for cur, c in by_cur.items():
            if not (c["expected"] or c["arrears"] or c["early"]):
                continue
            summary.append({
                "clientId": cid, "clientName": names[cid], "currency": cur,
                **{k: round(c[k], 2) for k in ("expected", "received", "cash", "gap", "arrears", "early")},
                "count": c["count"], "open": c["open"],
                "collectedPct": round(100 * c["received"] / c["expected"], 1) if c["expected"] else None,
                "avgDaysLate": round(c["lateDays"] / c["lateWeight"]) if c["lateWeight"] else None,
            })
    summary.sort(key=lambda s: (s["currency"], -s["gap"], s["clientName"]))

    totals = defaultdict(lambda: defaultdict(float))
    for s in summary:
        t = totals[s["currency"]]
        for k in ("expected", "received", "cash", "gap", "arrears", "early"):
            t[k] += s[k]
        t["count"] += s["count"]
        t["open"] += s["open"]
    totals = {cur: {**{k: round(v, 2) for k, v in t.items()},
                    "collectedPct": round(100 * t["received"] / t["expected"], 1) if t["expected"] else None,
                    "inPeriod": round(t["received"] + t["arrears"] + t["early"], 2)}
              for cur, t in totals.items()}
    expected_rows.sort(key=lambda r: (r["currency"], -r["gap"], r["dueDate"]))
    other_rows.sort(key=lambda r: (r["currency"], r["kind"], r["dueDate"]))
    return {"start": start.isoformat(), "end": end.isoformat(), "asAt": today().isoformat(),
            "totals": totals, "clients": summary, "expected": expected_rows, "other": other_rows}


# ---------------------------------------------------------------- downloads

SUMMARY_COLUMNS = [
    ("clientName", "Client", 30), ("currency", "Currency", 9), ("expected", "Expected", 16),
    ("received", "Received", 16), ("gap", "Gap", 16), ("collectedPct", "Collected %", 11),
    ("open", "Still open", 10), ("arrears", "Arrears collected", 16), ("early", "Paid early", 14),
    ("cash", "Cash (net)", 16), ("avgDaysLate", "Avg days late", 12),
]
EXPECTED_COLUMNS = [
    ("clientName", "Client", 26), ("number", "Document", 20), ("description", "Description", 36),
    ("currency", "Currency", 9), ("dueDate", "Due", 12), ("dueNote", "Due date", 10), ("expected", "Expected", 16),
    ("received", "Received", 16), ("gap", "Gap", 16), ("status", "Status", 11), ("lastPayment", "Last payment", 12),
]
OTHER_COLUMNS = [
    ("clientName", "Client", 26), ("number", "Document", 20), ("kind", "Why", 22), ("currency", "Currency", 9),
    ("dueDate", "Due", 12), ("received", "Received", 16), ("cash", "Cash (net)", 16),
]


def _period(data) -> str:
    return f"{kit.nice_date(data['start'])} to {kit.nice_date(data['end'])}"


def excel(data) -> bytes:
    tot = [{"clientName": "TOTAL", "currency": cur, **t, "_bold": True} for cur, t in sorted(data["totals"].items())]
    exp = [{**r, "dueNote": "estimated" if r["dueEstimated"] else ""} for r in data["expected"]]
    return build_workbook([
        ("Summary", f"Cash expected vs received - {_period(data)}", SUMMARY_COLUMNS, data["clients"] + tot,
         ("expected", "received", "gap", "arrears", "early", "cash")),
        ("Expected", "Documents due in the period", EXPECTED_COLUMNS, exp, ("expected", "received", "gap")),
        ("Other money in", "Money received in the period on documents due outside it", OTHER_COLUMNS, data["other"],
         ("received", "cash")),
    ])


def pdf(data) -> bytes:
    rep = kit.Report("Cash", "expected vs received", subtitle=_period(data),
                     reference=("As at", kit.nice_date(data["asAt"])), subject="Cash expected vs received")
    if not data["totals"]:
        rep.section("Nothing was due", bookmark=False)
        rep.note("No sent document fell due in this period, and nothing was knocked off on other documents.")
        return rep.output()
    curs = sorted(data["totals"])
    for cur in curs:
        t = data["totals"][cur]
        pct = t["collectedPct"]
        if t["count"]:
            rep.tiles([
                {"label": f"Expected ({cur})", "value": kit.money(t["expected"], cur), "span": 4, "lead": True,
                 "hint": f"{int(t['count'])} document{'s' if t['count'] != 1 else ''} due"},
                {"label": f"Received on them ({cur})", "value": kit.money(t["received"], cur), "span": 4,
                 "lead": True, "tone": "in", "hint": f"{pct}% collected" if pct is not None else ""},
                {"label": f"Gap ({cur})", "value": kit.money(t["gap"], cur), "span": 4, "lead": True,
                 "tone": "warn" if t["gap"] > 0.005 else None, "hint": f"{int(t['open'])} still open"},
            ])
        if t["arrears"] or t["early"]:
            rep.tiles([
                {"label": "Arrears collected", "value": kit.money(t["arrears"], cur), "span": 4, "tone": "in",
                 "hint": "On documents due before the period"},
                {"label": "Paid early", "value": kit.money(t["early"], cur), "span": 4, "tone": "in",
                 "hint": "On documents due after the period"},
                {"label": "All settled in period", "value": kit.money(t["inPeriod"], cur), "span": 4,
                 "hint": f"Cash to bank {kit.money(t['cash'], cur)} on expected"},
            ])
        if t["expected"]:
            rep.bar([("Received", t["received"], kit.TEAL), ("Gap", t["gap"], kit.RED)], cur)

    client_cols = [
        {"key": "clientName", "label": "Client", "span": 4, "bold": True},
        {"key": "expected", "label": "Expected", "span": 2, "align": "right", "money": True},
        {"key": "received", "label": "Received", "span": 2, "align": "right", "money": True, "tone": "in"},
        {"key": "gap", "label": "Gap", "span": 2, "align": "right", "money": True, "tone": "warn"},
        {"key": "pctText", "label": "Collected", "span": 1, "align": "right"},
        {"key": "lateText", "label": "Days late", "span": 1, "align": "right"},
    ]
    doc_cols = [
        {"key": "number", "label": "Document", "span": 3, "bold": True},
        {"key": "clientName", "label": "Client", "span": 3},
        {"key": "dueText", "label": "Due", "span": 2},
        {"key": "expected", "label": "Expected", "span": 2, "align": "right", "money": True},
        {"key": "gap", "label": "Gap", "span": 2, "align": "right", "money": True, "tone": "warn"},
    ]
    for cur in curs:
        rows = [{**s, "pctText": f"{s['collectedPct']:.0f}%" if s["collectedPct"] is not None else "-",
                 "lateText": str(s["avgDaysLate"]) if s["avgDaysLate"] is not None else "-"}
                for s in data["clients"] if s["currency"] == cur and s["expected"]]
        if rows:
            t = data["totals"][cur]
            rep.section(f"By client ({cur})", "Biggest gap first")
            rep.table(client_cols, rows, [{"clientName": "Total", "expected": t["expected"], "received": t["received"],
                                           "gap": t["gap"]}])
        gaps = [{**r, "dueText": kit.nice_date(r["dueDate"]) + (" *" if r["dueEstimated"] else "")}
                for r in data["expected"] if r["currency"] == cur and r["gap"] > 0.005]
        if gaps:
            rep.section(f"Where the {cur} gap is", "Documents due in the period and not fully paid")
            rep.table(doc_cols, gaps, [{"number": "Total", "expected": sum(r["expected"] for r in gaps),
                                        "gap": sum(r["gap"] for r in gaps)}])
    if any(r["dueEstimated"] for r in data["expected"]):
        rep.note("* No due date on the document: due date taken as its date plus the client's payment terms.")
    rep.note("Received counts only payments knocked off on Receive Payment, at their gross value "
             "(deductions such as VAT, WHT and NCD included).")
    return rep.output()
