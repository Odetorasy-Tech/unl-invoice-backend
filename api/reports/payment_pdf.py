"""
Payment PDFs on the report kit:
- payment_record_pdf: one payment (PMT-YYYY-NNNN): what came in, the deductions, every document it paid;
- payment_report_pdf: payments between two dates, totals per currency, one row per payment ID.
Internal documents, so document and payment numbers link back to their pages in the app.
"""
from . import kit


def _period(date_from, date_to) -> str:
    if date_from and date_to:
        return f"{kit.nice_date(date_from)} to {kit.nice_date(date_to)}"
    if date_from:
        return f"From {kit.nice_date(date_from)}"
    if date_to:
        return f"Up to {kit.nice_date(date_to)}"
    return "All dates"


def payment_record_pdf(data: dict) -> bytes:
    cur = data.get("currency") or "NGN"
    t = data["totals"]
    rep = kit.Report("Payment", "record", subtitle=f"{data.get('clientName') or ''}  ·  received {kit.nice_date(data.get('receivedDate'))}",
                     reference=("Payment ID", data.get("internalId") or ""), subject=f"Payment {data.get('internalId')}")

    # 1. what matters most: paid, withheld, received
    rep.tiles([
        {"label": "Total paid (gross)", "value": kit.money(t["gross"], cur), "span": 4, "lead": True,
         "hint": f"{len(data['lines'])} document{'s' if len(data['lines']) != 1 else ''} settled"},
        {"label": "Total deductions", "value": kit.money(t["totalDeductions"], cur), "span": 4, "lead": True,
         "hint": "VAT, WHT, NCD and other"},
        {"label": "Net received", "value": kit.money(t["net"], cur), "span": 4, "lead": True, "tone": "in",
         "hint": "What reached the bank"},
    ])
    # 2. the breakdown of the deductions
    rep.tiles([
        {"label": "VAT deducted", "value": kit.money(t["vat"], cur), "span": 3},
        {"label": "WHT", "value": kit.money(t["wht"], cur), "span": 3},
        {"label": "NCD", "value": kit.money(t["ncd"], cur), "span": 3},
        {"label": "Other", "value": kit.money(t["otherDeductions"], cur), "span": 3, "hint": "Cabotage and bank charges"},
    ])
    rep.section("Payment")
    advices = ", ".join(a.get("clientAdviceNumber") or a.get("internalId") or "" for a in data.get("advices") or []) or "–"
    rep.facts([
        ("Client", f"{data.get('clientName') or '–'} ({data.get('clientCode') or '–'})"),
        ("Date received", kit.nice_date(data.get("receivedDate"))),
        ("Amount received", kit.money(data.get("amount"), cur)),
        ("Bank reference", data.get("bankReference") or "–"),
        ("Payment advice", advices),
        ("Not yet allocated", kit.money(data.get("unallocated") or 0, cur)),
    ])
    # 3. the detail
    rep.section("Documents paid", f"Amounts in {cur}")
    columns = [
        {"key": "documentNumber", "label": "Document", "span": 2, "bold": True, "link": "_url"},
        {"key": "gross", "label": "Gross", "span": 2, "align": "right", "money": True},
        {"key": "vat", "label": "VAT", "span": 2, "align": "right", "money": True},
        {"key": "wht", "label": "WHT", "span": 2, "align": "right", "money": True},
        {"key": "ncd", "label": "NCD", "span": 1, "align": "right", "money": True},
        {"key": "otherDeductions", "label": "Other", "span": 1, "align": "right", "money": True},
        {"key": "net", "label": "Net", "span": 2, "align": "right", "money": True, "tone": "in"},
    ]
    rows = [{**x, "_url": kit.app_url(x.get("href") or "")} for x in data["lines"]]
    rep.table(columns, rows, [{"documentNumber": "Total", **t}])
    if data.get("notes"):
        rep.note(f"Notes: {data['notes']}")
    return rep.output()


def payment_report_pdf(data: dict, filters: str = "") -> bytes:
    period = _period(data.get("from"), data.get("to"))
    rep = kit.Report("Payment", "report", subtitle=f"{period}{'  ·  ' + filters if filters else ''}",
                     reference=("Payments", str(sum(t["count"] for t in data["totals"].values()))),
                     orientation="landscape", subject=f"Payment report, {period}")
    if not data["payments"]:
        rep.section("No payments", bookmark=False)
        rep.note("No payments were received in this period with these filters.")
        return rep.output()

    # 1. totals per currency
    for cur, t in data["totals"].items():
        rep.section(f"{cur} totals", f"{t['count']} payment{'s' if t['count'] != 1 else ''}")
        rep.tiles([
            {"label": "Gross settled", "value": kit.money(t["gross"], cur), "span": 3, "lead": True},
            {"label": "VAT + WHT", "value": kit.money(t["vat"] + t["wht"], cur), "span": 3, "lead": True,
             "hint": f"VAT {kit.money(t['vat'], cur)}  ·  WHT {kit.money(t['wht'], cur)}"},
            {"label": "NCD + other", "value": kit.money(t["ncd"] + t["otherDeductions"], cur), "span": 3, "lead": True,
             "hint": f"NCD {kit.money(t['ncd'], cur)}  ·  other {kit.money(t['otherDeductions'], cur)}"},
            {"label": "Net received", "value": kit.money(t["net"], cur), "span": 3, "lead": True, "tone": "in"},
        ])

    # 2. one row per payment, per currency
    columns = [
        {"key": "paymentId", "label": "Payment ID", "span": 2, "bold": True, "link": "_url"},
        {"key": "dateText", "label": "Date", "span": 1},
        {"key": "clientCode", "label": "Client", "span": 1},
        {"key": "documents", "label": "Documents", "span": 2},
        {"key": "gross", "label": "Gross", "span": 2, "align": "right", "money": True},
        {"key": "vat", "label": "VAT", "span": 1, "align": "right", "money": True},
        {"key": "wht", "label": "WHT", "span": 1, "align": "right", "money": True},
        {"key": "ncdOther", "label": "NCD + other", "span": 1, "align": "right", "money": True},
        {"key": "net", "label": "Net", "span": 1, "align": "right", "money": True, "tone": "in"},
    ]
    for cur, t in data["totals"].items():
        rows = []
        for g in data["payments"]:
            if g["currency"] != cur:
                continue
            gt = g["totals"]
            rows.append({**gt, "paymentId": g["paymentId"] or "On document", "dateText": kit.nice_date(g["date"]),
                         "clientCode": g["clientCode"], "documents": g["documents"],
                         "ncdOther": gt["ncd"] + gt["otherDeductions"],
                         "_url": kit.app_url(f"/payments/{g['receiptId']}") if g.get("receiptId") else None})
        rep.section(f"{cur} payments", f"Amounts in {cur}")
        rep.table(columns, rows, [{"paymentId": f"Total {cur}", **t, "ncdOther": t["ncd"] + t["otherDeductions"]}])
    return rep.output()
