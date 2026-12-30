"""
Excess report: every SE that billed more than its WCC or pro forma allows, shown line by line in
units, the same way as "Where the excess came from" on the Reconcile page:

    component, unit, units on the WCC, units billed, extra units x rate = excess, the SE and invoice.

Each currency of a dual-currency SE is shown on its own. A line is "Logged" when someone recorded the
reason (SeExcessItem), else "Suggested" (worked out by comparing the lines). Only lines the SE billed on
an invoice can carry an excess: a logged reason on a line the SE never invoiced is left out. Excess that no line
explains (the totals do not add up line by line) shows as "Not explained by a line".
Filters: client, SE date range, currency.
"""
from collections import defaultdict
from datetime import date

from api.lib import excess_lines as xl
from api.lib import reconcile as rc
from api.lib.tracking import _clients, today
from api.lib.xlsx_report import build_workbook
from api.models import ServiceEntry, Wcc

from . import kit

CURS = ("USD", "NGN")


def _docs(client_id=None):
    """Only documents with SEs: everything else can have no excess."""
    wcc_ids = set(ServiceEntry.objects.exclude(wcc_id=None).values_list("wcc_id", flat=True))
    wccs = Wcc.objects.filter(id__in=wcc_ids)
    if client_id:
        wccs = wccs.filter(client_id=client_id)
    docs = rc.wcc_docs(wccs.order_by("created_at"))
    pfi_ids = set(ServiceEntry.objects.exclude(pfi_id=None).values_list("pfi_id", flat=True))
    if pfi_ids:
        docs += [d for d in rc.pfi_docs(client_id) if d.id in pfi_ids]
    return docs


def _in_range(se_date, start, end):
    if not (start or end):
        return True
    if se_date is None:
        return False
    return (not start or se_date >= start) and (not end or se_date <= end)


def build(client_id=None, start: date | None = None, end: date | None = None, currency: str | None = None) -> dict:
    clients = _clients()
    docs = _docs(client_id)
    views = rc.compute(docs) if docs else {}
    se_dates = {s.id: s.se_date for s in ServiceEntry.objects.filter(
        id__in={se["id"] for v in views.values() for se in v["ses"]})}
    curs = [currency] if currency in CURS else list(CURS)

    rows, per_doc = [], []
    totals = {c: {"excess": 0.0, "lines": 0.0, "logged": 0.0, "notExplained": 0.0, "ses": set()} for c in CURS}
    for d in docs:
        v = views[(d.kind, d.id)]
        se_ex = {se["id"]: se for se in v["ses"]
                 if any(se["excess"][c] > 0.005 for c in curs) and _in_range(se_dates.get(se["id"]), start, end)}
        if not se_ex:
            continue
        b = xl.breakdown(d)
        client = clients.get(d.client_id)
        base = {"clientName": client.name if client else "", "clientCode": client.code if client else "",
                "docKind": d.kind, "docId": d.id, "docNumber": d.number, "docTitle": d.title,
                "link": f"/reconcile?kind={d.kind}&id={d.id}"}
        logged_keys = set()
        by_se_cur = defaultdict(float)
        for x in b["logged"]:
            if x["seId"] not in se_ex or x["currency"] not in curs or not x.get("invoiced", True):
                continue  # a line the SE never billed on an invoice can't carry an excess
            logged_keys.add((x["seId"], x["wccLineId"], x["component"].strip().lower(), x["reason"], x["currency"]))
            rows.append({**base, **_line(x), "status": "Logged"})
            by_se_cur[(x["seId"], x["currency"])] += x["amount"]
        for s in b["suggestions"]:
            if s["seId"] not in se_ex or s["currency"] not in curs:
                continue
            if (s["seId"], s["wccLineId"], s["component"].strip().lower(), s["reason"], s["currency"]) in logged_keys:
                continue
            rows.append({**base, **_line(s), "status": "Suggested"})
            by_se_cur[(s["seId"], s["currency"])] += s["amount"]
        doc_ex = {c: 0.0 for c in CURS}
        for se_id, se in se_ex.items():
            for c in curs:
                ex = se["excess"][c]
                if ex <= 0.005:
                    continue
                doc_ex[c] += ex
                t = totals[c]
                t["excess"] += ex
                t["ses"].add(se_id)
                gap = round(ex - by_se_cur.get((se_id, c), 0.0), 2)
                if gap > 1:  # the SE's excess is more than its lines explain
                    rows.append({**base, "seId": se_id, "seNumber": se["seNumber"], "invoiceNumber": "",
                                 "component": "Not explained by a line", "reason": "OTHER", "reasonLabel": "Not explained",
                                 "currency": c, "unit": "", "allowedQty": None, "billedQty": None, "excessQty": None,
                                 "unitRate": None, "amount": gap, "note": "SE total is above the WCC but no line shows why",
                                 "status": "Not explained"})
        per_doc.append({**base, "excess": {c: round(doc_ex[c], 2) for c in CURS},
                        "ses": [{"seId": i, "seNumber": s["seNumber"], "excess": s["excess"]} for i, s in se_ex.items()]})

    for r in rows:
        t = totals[r["currency"]]
        if r["status"] == "Logged":
            t["logged"] += r["amount"]
            t["lines"] += r["amount"]
        elif r["status"] == "Suggested":
            t["lines"] += r["amount"]
        else:
            t["notExplained"] += r["amount"]
    rows.sort(key=lambda r: (r["currency"], r["clientName"], r["docNumber"], r["seNumber"] or "", r["status"] != "Logged"))
    return {
        "asAt": today().isoformat(), "start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
        "totals": {c: {"excess": round(t["excess"], 2), "logged": round(t["logged"], 2), "lines": round(t["lines"], 2),
                       "notExplained": round(t["notExplained"], 2), "ses": len(t["ses"])}
                   for c, t in totals.items() if t["excess"] > 0.005},
        "rows": rows, "documents": per_doc,
    }


def _line(x) -> dict:
    return {"seId": x["seId"], "seNumber": x["seNumber"], "invoiceNumber": x.get("invoiceNumber") or "",
            "component": x["component"], "reason": x["reason"], "reasonLabel": x["reasonLabel"],
            "currency": x["currency"], "unit": x.get("unit") or "", "allowedQty": x.get("allowedQty"),
            "billedQty": x.get("billedQty"), "excessQty": x.get("excessQty"), "unitRate": x.get("unitRate"),
            "amount": round(float(x["amount"]), 2), "note": x.get("note") or ""}


# ---------------------------------------------------------------- downloads

COLUMNS = [
    ("clientName", "Client", 24), ("docNumber", "WCC / PFI", 18), ("seNumber", "SE", 16),
    ("invoiceNumber", "Invoice", 18), ("component", "Component", 32), ("reasonLabel", "Why", 22),
    ("unit", "Unit", 9), ("allowedQty", "Units on WCC", 12), ("billedQty", "Units on this SE", 13),
    ("excessQty", "Extra units", 11), ("currency", "Currency", 9), ("unitRate", "Rate", 14),
    ("amount", "Excess", 16), ("status", "Status", 13), ("note", "Note", 34),
]


def _period(data) -> str:
    if data["start"] or data["end"]:
        a = kit.nice_date(data["start"]) if data["start"] else "the start"
        b = kit.nice_date(data["end"]) if data["end"] else "today"
        return f"SEs dated {a} to {b}"
    return "All SEs"


def excel(data) -> bytes:
    sheets = []
    for c in CURS:
        rows = [r for r in data["rows"] if r["currency"] == c]
        if rows:
            sheets.append((f"{c} excess", f"{c} excess, line by line - {_period(data)}", COLUMNS, rows, ("amount",)))
    if not sheets:
        sheets.append(("Excess", "No excess", COLUMNS, [], ()))
    return build_workbook(sheets)


def pdf(data) -> bytes:
    rep = kit.Report("Excess", "line by line", subtitle=_period(data),
                     reference=("As at", kit.nice_date(data["asAt"])), subject="SE excess report")
    if not data["totals"]:
        rep.section("No excess", bookmark=False)
        rep.note("No SE in this selection billed more than its WCC or pro forma allows.")
        return rep.output()
    cols = [
        {"key": "where", "label": "SE / component", "span": 3, "bold": True},
        {"key": "units", "label": "Units WCC / SE", "span": 2, "align": "right"},
        {"key": "extra", "label": "Extra x rate", "span": 3, "align": "right"},
        {"key": "amount", "label": "Excess", "span": 2, "align": "right", "money": True, "tone": "warn"},
        {"key": "status", "label": "Status", "span": 2},
    ]
    for c, t in sorted(data["totals"].items()):
        rep.tiles([
            {"label": f"Excess ({c})", "value": kit.money(t["excess"], c), "span": 4, "lead": True, "tone": "warn",
             "hint": f"{t['ses']} SE{'s' if t['ses'] != 1 else ''}"},
            {"label": "Shown line by line", "value": kit.money(t["lines"], c), "span": 4,
             "hint": f"{kit.money(t['logged'], c)} logged with a reason"},
            {"label": "Not explained by a line", "value": kit.money(t["notExplained"], c), "span": 4,
             "tone": "warn" if t["notExplained"] > 1 else None},
        ])
        by_doc = defaultdict(list)
        for r in data["rows"]:
            if r["currency"] == c:
                by_doc[(r["clientName"], r["docNumber"], r["docTitle"])].append(r)
        for (client, number, title), rs in by_doc.items():
            rep.section(f"{number} ({c})", f"{client}{' - ' + title if title else ''}")
            out = []
            for r in rs:
                units = "" if r["allowedQty"] is None else f"{_n(r['allowedQty'])} / {_n(r['billedQty'])}"
                extra = "" if r["excessQty"] is None else f"{_n(r['excessQty'])} {r['unit']} x {kit.money(r['unitRate'], c)}".strip()
                out.append({"where": f"{r['seNumber']} - {r['component']}", "units": units, "extra": extra,
                            "amount": r["amount"], "status": r["status"]})
            rep.table(cols, out, [{"where": "Total", "amount": sum(r["amount"] for r in rs)}])
    rep.note("Logged = a reason was recorded on Reconcile. Suggested = worked out by comparing the WCC lines with "
             "what the SE's invoices billed (same rate, more units). Each currency is shown on its own.")
    return rep.output()


def _n(v) -> str:
    if v is None:
        return ""
    v = float(v)
    return f"{v:,.0f}" if v == int(v) else f"{v:,.4f}".rstrip("0").rstrip(".")
