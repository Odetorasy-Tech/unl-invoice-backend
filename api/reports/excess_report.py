"""
Excess report. The main table: ONE table for all WCCs, one row per line billed above the WCC:

    S/N | service description | WCC value USD | WCC value NGN | SE value USD | SE value NGN |
    difference USD | difference NGN | difference USD in NGN (at the agreed rate) | combined NGN

A line in both currencies (a dual-currency WCC and SE) is one row carrying both.
Below the total: excess already used on other documents, and what is still available.
Units (2 extra nights and so on) are for us only: they stay in the line-by-line rows ("rows") used on screen.

Line-by-line rows: every SE with excess STILL AVAILABLE (excess already used to cover another document
is left out), shown line by line in units, the same way as "Where the excess came from" on the Reconcile page:

    component, unit, units on the WCC, units billed, extra units x rate = excess, the SE and invoice.

Each currency of a dual-currency SE is shown on its own. A line is "Logged" when someone recorded the
reason (SeExcessItem), else "Suggested" (worked out by comparing the lines). Only lines the SE billed on
an invoice can carry an excess: a logged reason on a line the SE never invoiced is left out. Excess that no line
explains can only come from an invoice saved without its lines (older records): shown as
"Invoice saved without line details", so the invoice can be fixed.
Filters: client, SE date range, currency.
"""
from collections import defaultdict
from datetime import date

from api.reports.distribution import doc_label, grouped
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

    rows, per_doc, tables = [], [], []
    totals = {c: {"excess": 0.0, "available": 0.0, "used": 0.0, "lines": 0.0, "logged": 0.0, "notExplained": 0.0,
                  "ses": set()} for c in CURS}
    for d in docs:
        v = views[(d.kind, d.id)]
        # only excess still available: what has been used to cover another document is no longer excess
        se_ex = {se["id"]: se for se in v["ses"]
                 if any(se["excessAvailable"][c] > 1 for c in curs) and _in_range(se_dates.get(se["id"]), start, end)}
        if not se_ex:
            continue
        b = xl.breakdown(d)
        client = clients.get(d.client_id)
        base = {"clientName": client.name if client else "", "clientCode": client.code if client else "",
                "docKind": d.kind, "docId": d.id, "docNumber": d.number, "docTitle": d.title, "docLabel": doc_label(d),
                "link": f"/reconcile?kind={d.kind}&id={d.id}"}
        logged_keys = set()
        by_se_cur = defaultdict(float)
        for x in b["logged"]:
            if x["seId"] not in se_ex or x["currency"] not in curs or not x.get("invoiced", True) \
                    or se_ex[x["seId"]]["excessAvailable"][x["currency"]] <= 1:
                continue  # a line the SE never billed on an invoice can't carry an excess
            logged_keys.add((x["seId"], x["wccLineId"], x["component"].strip().lower(), x["reason"], x["currency"]))
            rows.append({**base, **_line(x), "status": "Logged"})
            by_se_cur[(x["seId"], x["currency"])] += x["amount"]
        for s in b["suggestions"]:
            if s["seId"] not in se_ex or s["currency"] not in curs or se_ex[s["seId"]]["excessAvailable"][s["currency"]] <= 1:
                continue
            if (s["seId"], s["wccLineId"], s["component"].strip().lower(), s["reason"], s["currency"]) in logged_keys:
                continue
            rows.append({**base, **_line(s), "status": "Suggested"})
            by_se_cur[(s["seId"], s["currency"])] += s["amount"]
        doc_ex = {c: 0.0 for c in CURS}
        for se_id, se in se_ex.items():
            for c in curs:
                ex, avail = se["excess"][c], se["excessAvailable"][c]
                if avail <= 1:
                    continue
                doc_ex[c] += avail
                t = totals[c]
                t["excess"] += ex
                t["available"] += avail
                t["used"] += max(ex - avail, 0.0)
                t["ses"].add(se_id)
                for r in rows:  # say on each line how much of this SE's excess is still free
                    if r["seId"] == se_id and r["currency"] == c:
                        r["seExcess"], r["seAvailable"] = round(ex, 2), round(avail, 2)
                gap = round(ex - by_se_cur.get((se_id, c), 0.0), 2)
                if gap > 1:  # the SE's excess is more than its lines explain
                    rows.append({**base, "seId": se_id, "seNumber": se["seNumber"], "invoiceNumber": "",
                                 "component": "Invoice saved without line details", "reason": "OTHER", "reasonLabel": "No line details",
                                 "currency": c, "unit": "", "allowedQty": None, "billedQty": None, "excessQty": None,
                                 "unitRate": None, "amount": gap,
                                 "note": "this SE's invoice has no lines saved, so the line can't be shown: add the lines to the invoice",
                                 "status": "No line details", "seExcess": round(ex, 2), "seAvailable": round(avail, 2)})
        used = {c: round(sum(max(se["excess"][c] - se["excessAvailable"][c], 0.0) for se in se_ex.values()), 2) for c in CURS}
        table = _main_table(d, b, curs, used)
        if table["rows"]:
            tables.append({**base, **table})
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
    rows.sort(key=lambda r: (r["currency"], r["clientName"], r["docLabel"], r["docNumber"], r["seNumber"] or "", r["status"] != "Logged"))
    return {
        "asAt": today().isoformat(), "start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
        "totals": {c: {"excess": round(t["excess"], 2), "available": round(t["available"], 2), "used": round(t["used"], 2),
                       "logged": round(t["logged"], 2), "lines": round(t["lines"], 2),
                       "notExplained": round(t["notExplained"], 2), "ses": len(t["ses"])}
                   for c, t in totals.items() if t["available"] > 1},
        "rows": rows, "documents": per_doc, "tables": tables,
        "grand": {k: round(sum(t["total"][k] or 0 for t in tables), 2) for k in VALUE_KEYS}
                 | {"available": round(sum(t["available"]["combinedNgn"] or 0 for t in tables), 2)},
    }


VALUE_KEYS = ("wccUSD", "wccNGN", "seUSD", "seNGN", "diffUSD", "diffNGN", "diffUsdInNgn", "combinedNgn")


def _main_table(d, b, curs, used) -> dict:
    """One row per WCC line billed above the WCC. A dual-currency line is ONE row with both currencies:
    WCC value USD + NGN, SE value USD + NGN, the difference USD + NGN, USD in NGN, combined NGN."""
    rate = float(d.excess_rate) if getattr(d, "excess_rate", None) else None
    groups: dict = {}  # one per WCC line (both currencies), in document order

    def put(key, desc, cur, wcc, se, diff, moved=0.0):
        g = groups.setdefault(key, {"description": desc, "wccUSD": 0.0, "wccNGN": 0.0, "seUSD": 0.0, "seNGN": 0.0,
                                    "diffUSD": 0.0, "diffNGN": 0.0, "moved": {}})
        g[f"wcc{cur}"] += wcc
        g[f"se{cur}"] += se
        g[f"diff{cur}"] += diff
        if moved > 1:
            g["moved"][cur] = moved

    for l in b["lines"]:
        if l["currency"] not in curs:
            continue
        # part of the line's excess covers other lines (chosen on Reconcile): that part is not excess here
        moved = l.get("coveredOut") or 0
        diff = round(l["billedAmount"] - l["allowedAmount"] - moved, 2)
        key = l.get("wccLineId") or l["key"].split(":")[0]
        put(key, l["description"], l["currency"], l["allowedAmount"], l["billedAmount"] - moved, max(diff, 0.0), moved)
    for x in b["notOnDoc"]:  # billed, but not a line of the WCC
        if x["currency"] in curs and x["amount"] > 1:
            put(f"x:{x['description'].strip().lower()}", f"{x['description']} (not on the {d.kind})",
                x["currency"], 0.0, x["amount"], x["amount"])

    rows = []
    for g in groups.values():
        if g["diffUSD"] <= 1 and g["diffNGN"] <= 1:
            continue  # only lines with a difference
        desc = g["description"]
        if g["moved"]:
            desc += " (" + ", ".join(f"{'$' if c == 'USD' else '₦'}{m:,.2f}" for c, m in g["moved"].items()) + " moved to other lines)"
        usd, ngn_ = round(g["diffUSD"], 2), round(g["diffNGN"], 2)
        in_ngn = (round(usd * rate, 2) if rate else None) if usd else 0.0
        rows.append({"sn": len(rows) + 1, "description": desc,
                     **{k: round(g[k], 2) for k in ("wccUSD", "wccNGN", "seUSD", "seNGN")},
                     "diffUSD": usd, "diffNGN": ngn_, "diffUsdInNgn": in_ngn,
                     "combinedNgn": None if in_ngn is None else round(ngn_ + in_ngn, 2)})

    def tot(key):
        vals = [r[key] for r in rows]
        return None if any(v is None for v in vals) else round(sum(vals), 2)

    total = {k: tot(k) for k in VALUE_KEYS}
    used_usd, used_ngn = used.get("USD", 0.0) if "USD" in curs else 0.0, used.get("NGN", 0.0) if "NGN" in curs else 0.0
    used_in = (round(used_usd * rate, 2) if rate else None) if used_usd else 0.0
    used_row = {"diffUSD": used_usd, "diffNGN": used_ngn, "diffUsdInNgn": used_in,
                "combinedNgn": None if used_in is None else round(used_ngn + used_in, 2)}
    avail = {k: (None if total[k] is None or used_row[k] is None else round(total[k] - used_row[k], 2))
             for k in ("diffUSD", "diffNGN", "diffUsdInNgn", "combinedNgn")}
    return {"rate": rate, "rows": rows, "total": total, "used": used_row, "available": avail,
            "hasUsed": bool(used_usd > 1 or used_ngn > 1)}


def _line(x) -> dict:
    return {"seId": x["seId"], "seNumber": x["seNumber"], "invoiceNumber": x.get("invoiceNumber") or "",
            "component": x["component"], "reason": x["reason"], "reasonLabel": x["reasonLabel"],
            "currency": x["currency"], "unit": x.get("unit") or "", "allowedQty": x.get("allowedQty"),
            "billedQty": x.get("billedQty"), "excessQty": x.get("excessQty"), "unitRate": x.get("unitRate"),
            "amount": round(float(x["amount"]), 2), "note": x.get("note") or ""}


# ---------------------------------------------------------------- downloads

COLUMNS = [
    ("clientName", "Client", 24), ("seNumber", "SE", 16),
    ("invoiceNumber", "Invoice", 18), ("component", "Component", 32), ("reasonLabel", "Why", 22),
    ("unit", "Unit", 9), ("allowedQty", "Units on WCC", 12), ("billedQty", "Units on this SE", 13),
    ("excessQty", "Extra units", 11), ("currency", "Currency", 9), ("unitRate", "Rate", 14),
    ("amount", "Excess", 16), ("seAvailable", "SE excess still free", 16), ("status", "Status", 13), ("note", "Note", 34),
]


def _period(data) -> str:
    if data["start"] or data["end"]:
        a = kit.nice_date(data["start"]) if data["start"] else "the start"
        b = kit.nice_date(data["end"]) if data["end"] else "today"
        return f"SEs dated {a} to {b}"
    return "All SEs"


MAIN_COLUMNS = [
    ("sn", "S/N", 6), ("description", "Service description", 42),
    ("wccUSD", "WCC value USD", 15), ("wccNGN", "WCC value NGN", 18),
    ("seUSD", "SE value USD", 15), ("seNGN", "SE value NGN", 18),
    ("diffUSD", "Difference USD", 15), ("diffNGN", "Difference NGN", 18),
    ("diffUsdInNgn", "Difference USD in NGN", 20), ("combinedNgn", "Combined NGN value", 20),
]
MAIN_MONEY = VALUE_KEYS


def _heading(t) -> str:
    rate = f"rate {t['rate']:,.2f} to $1" if t["rate"] else "no exchange rate set"
    pfi = "" if t["docKind"] == "WCC" else "Pro forma: "
    return f"{pfi}{t['docLabel']}  ({t['clientName']} · {rate})"


def one_table(data) -> tuple[list, list]:
    """ONE table for every WCC: a bold row with the job description, its lines under it, a thick line
    between WCCs; S/N runs through the whole table. Then the totals of everything."""
    rows, n = [], 0
    for i, t in enumerate(data.get("tables") or []):
        rows.append({"description": _heading(t), "_head": True, "_rule": i > 0})
        for r in t["rows"]:
            n += 1
            rows.append({**r, "sn": n})
    g = data["grand"]
    keys = ("diffUSD", "diffNGN", "diffUsdInNgn", "combinedNgn")
    totals = [{"description": "Total", **{k: g[k] for k in VALUE_KEYS}}]
    used = {k: round(sum((t["used"][k] or 0) for t in data.get("tables") or []), 2) for k in keys}
    if any(abs(v) > 1 for v in used.values()):
        totals.append({"description": "Less: excess already used on other documents", **used})
        totals.append({"description": "Excess still available", **{k: round((g[k] or 0) - used[k], 2) for k in keys}})
    return rows, totals


def excel(data) -> bytes:
    rows, totals = one_table(data)
    main = rows + [{**t, "_bold": True} for t in totals]
    sheets = [("Excess", f"WCC to SE excess - {_period(data)}", MAIN_COLUMNS, main, MAIN_MONEY)]
    for c in CURS:
        rows = [r for r in data["rows"] if r["currency"] == c]
        if rows:
            sheets.append((f"{c} line detail", f"{c} excess line by line (internal) - {_period(data)}", COLUMNS,
                           grouped(rows, heading=lambda r: (f"WCC: {r['docLabel']}" if r["docKind"] == "WCC" else r["docLabel"])
                                   + f"   ({r['clientName']})"), ("amount",)))
    return build_workbook(sheets)


def pdf(data) -> bytes:
    rep = kit.Report("WCC to SE", "excess", subtitle=_period(data), orientation="landscape",
                     reference=("As at", kit.nice_date(data["asAt"])), subject="WCC to SE excess report")
    tables = data.get("tables") or []
    if not tables:
        rep.section("No excess", bookmark=False)
        rep.note("No SE in this selection billed more than its WCC, or the excess has all been used.")
        return rep.output()
    g = data["grand"]
    rep.tiles([
        {"label": "Excess still available (combined NGN)", "value": kit.money(g["available"], "NGN"), "span": 4,
         "lead": True, "tone": "warn", "hint": f"{len(tables)} WCC{'s' if len(tables) != 1 else ''}"},
        {"label": "Difference USD", "value": kit.money(g["diffUSD"], "USD"), "span": 4,
         "hint": f"{kit.money(g['diffUsdInNgn'], 'NGN')} in NGN"},
        {"label": "Difference NGN", "value": kit.money(g["diffNGN"], "NGN"), "span": 4},
    ])
    cols = [
        {"key": "sn", "label": "S/N", "span": 0.45, "align": "center"},
        {"key": "description", "label": "Service description", "span": 2.35, "bold": True},
        {"key": "wccUSD", "label": "WCC USD", "span": 0.95, "align": "right", "money": True},
        {"key": "wccNGN", "label": "WCC NGN", "span": 1.25, "align": "right", "money": True},
        {"key": "seUSD", "label": "SE USD", "span": 0.95, "align": "right", "money": True},
        {"key": "seNGN", "label": "SE NGN", "span": 1.25, "align": "right", "money": True},
        {"key": "diffUSD", "label": "Diff. USD", "span": 0.95, "align": "right", "money": True},
        {"key": "diffNGN", "label": "Diff. NGN", "span": 1.2, "align": "right", "money": True},
        {"key": "diffUsdInNgn", "label": "USD in NGN", "span": 1.3, "align": "right", "money": True},
        {"key": "combinedNgn", "label": "Combined NGN", "span": 1.35, "align": "right", "money": True, "tone": "warn"},
    ]
    rows, totals = one_table(data)
    rep.section("Excess by WCC line", "one table for all WCCs", bookmark=False)
    rep.table(cols, rows, totals)
    rep.note("A line in both currencies is one row with its USD and NGN values. USD is turned into NGN at the rate "
             "shown for each WCC. Difference = what the SE's invoices billed on the line minus the WCC value of the line.")
    return rep.output()


def _n(v) -> str:
    if v is None:
        return ""
    v = float(v)
    return f"{v:,.0f}" if v == int(v) else f"{v:,.4f}".rstrip("0").rstrip(".")
