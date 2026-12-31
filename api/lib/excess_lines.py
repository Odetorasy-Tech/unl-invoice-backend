"""
Where exactly an SE's excess came from: the WCC (or PFI) line by line against what its SEs billed.

Example: the WCC allows 6 days of operating rate at $10,000; the SEs' invoices billed 8 days.
The comparison shows 2 extra days x $10,000 = $20,000 on that line, and which SE carried them.

What a document allows
  WCC: each line, per currency it is priced in: quantity (amount / rate, so a rig line's share
  is already in it), rate, amount. PFI: the pro forma's own lines (and its markup).
What its SEs billed
  The invoices of the document's own SEs (matched by SE number): general invoice lines (plus
  markup), location invoice rate lines (billable days x daily rate) and catering lines. A split
  invoice (USD and NGN parts) is counted once.
Matching
  The rate does not change between WCC, SE and invoice; the units do. A billed line goes to the
  document line with the same rate (same currency); the description only decides between lines
  sharing a rate. The excess on a line is (units billed - units on the WCC) x the rate.
Per SE
  SEs use a line's allowance in SE order (the same order as the reconciliation). The SE whose
  quantity goes past what is left carries the extra.
Covers (LineCover)
  A person can say the excess on one line covers another line of the same document that was not
  (fully) invoiced (an SE billed one line that stands for several WCC lines). Never automatic: a line
  nobody covers is "not invoiced". The cover takes the excess off the line (latest SE first), so that
  part counts towards the document instead of being excess.
The log (SeExcessItem)
  Suggestions are not saved by themselves. A person logs them (or types their own), so the
  excess is explained on record: quantity, unit, unit rate and amount per line.
"""
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from difflib import SequenceMatcher
import re

from django.utils import timezone

from api.lib import reconcile as rc
from api.lib.errors import ApiError
from api.models import (
    Invoice,
    LocationInvoice,
    LocationInvoiceCateringLine,
    LocationInvoiceRateLine,
    SeExcessItem,
    ServiceEntry,
    WccLineItem,
)

ZERO = Decimal(0)
CENT = Decimal("0.01")
QTY = Decimal("0.0001")
TOLERANCE = Decimal(1)  # money differences up to 1 (dollar / naira) are ignored
REASONS = {"QTY": "More quantity than allowed", "RATE": "Higher rate than allowed",
           "NOT_ON_DOC": "Not on the WCC", "AMOUNT": "Billed more on the line", "OTHER": "Other"}


def _d(v) -> Decimal:
    try:
        return Decimal(str(v if v not in (None, "") else 0))
    except Exception:  # noqa: BLE001
        return ZERO


def _m(v) -> Decimal:
    return _d(v).quantize(CENT, ROUND_HALF_UP)


def _f(v):
    return None if v is None else float(v)


def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _same_rate(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= max(CENT, abs(b) * Decimal("0.001"))


# ---------------------------------------------------------------- what the document allows


def doc_lines(doc) -> list[dict]:
    out = []
    if doc.kind == "WCC":
        for li in WccLineItem.objects.filter(wcc_id=doc.id).order_by("id"):
            for cur in ("USD", "NGN"):
                rate = _d(getattr(li, f"rate_{cur.lower()}"))
                amount = _d(getattr(li, f"amount_{cur.lower()}"))
                if not amount and not rate:
                    continue
                qty = (amount / rate) if rate else _d(li.effective_qty or li.actual_qty or li.quantity)
                if not amount:
                    amount = qty * rate
                out.append({"key": f"W{li.id}:{cur}", "wccLineId": li.id, "description": li.description or "",
                            "unit": li.uom or "", "currency": cur, "qty": qty.quantize(QTY), "rate": rate,
                            "amount": _m(amount), "role": (li.line_role or "").lower()})
        return out
    lead = doc.obj
    # a split pro forma is priced in its own currency; the split only says how it is paid
    cur = lead.currency if lead.is_split else (lead.pfi_currency or lead.currency)
    for i, li in enumerate([x or {} for x in (lead.line_items or [])]):
        qty, rate = _d(li.get("qty")), _d(li.get("rate"))
        out.append({"key": f"P{i}:{cur}", "wccLineId": None, "description": li.get("description") or "",
                    "unit": "", "currency": cur, "qty": qty, "rate": rate,
                    "amount": _m(li.get("amount") if li.get("amount") is not None else qty * rate), "role": ""})
    if _d(lead.service_charge) > 0:
        out.append({"key": f"PM:{cur}", "wccLineId": None, "description": "Markup / service charge", "unit": "",
                    "currency": cur, "qty": Decimal(1), "rate": _m(lead.service_charge),
                    "amount": _m(lead.service_charge), "role": "markup"})
    return out


# ---------------------------------------------------------------- what its SEs billed


def _batches(objs, per_currency=False):
    """
    One invoice per split batch: the parts of a split invoice repeat the same lines.
    Location invoices (per_currency): a batch holds one invoice PER CURRENCY, each with its own lines
    (the USD lines on one, the NGN lines on the other), so keep one per currency, not one per batch.
    """
    seen, out = set(), []
    for o in sorted(objs, key=lambda x: x.id):
        batch = getattr(o, "split_batch_id", None)
        key = (f"{batch}:{o.currency}" if per_currency else batch) if batch else f"#{o.id}"
        if key in seen:
            continue
        seen.add(key)
        out.append(o)
    return out


def billed_lines(doc) -> tuple[list, list]:
    """(own SEs in SE order, billed lines). Each line names its SE and invoice."""
    field = rc._own_field(doc.kind)
    ses = sorted(ServiceEntry.objects.filter(**{field: doc.id}), key=rc._se_order)
    by_number = {s.se_number: s for s in ses}
    numbers = list(by_number)
    lines = []
    if not numbers:
        return ses, lines
    from django.db.models.functions import Trim, Upper

    for model in (Invoice, LocationInvoice):
        qs = model.objects.annotate(_se=Upper(Trim("se_number"))).filter(_se__in=numbers)
        grouped = defaultdict(list)
        for inv in qs:
            grouped[inv._se].append(inv)
        for se_no, invs in grouped.items():
            se = by_number[se_no]
            for inv in _batches(invs, per_currency=model is LocationInvoice):
                base = {"seId": se.id, "seNumber": se.se_number, "invoiceNumber": inv.invoice_number}
                if model is Invoice:
                    cur = inv.currency
                    for idx, li in enumerate([x or {} for x in (inv.line_items or [])]):
                        qty, rate = _d(li.get("qty")), _d(li.get("rate"))
                        lines.append({**base, "lineRef": f"INVOICE:{inv.id}:{idx}",
                                      "description": li.get("description") or "", "unit": "", "currency": cur,
                                      "qty": qty, "rate": rate, "role": "",
                                      "amount": _m(li.get("amount") if li.get("amount") is not None else qty * rate)})
                    if _d(inv.service_charge) > 0:
                        lines.append({**base, "lineRef": f"INVOICE:{inv.id}:markup",
                                      "description": "Markup / service charge", "unit": "", "currency": cur,
                                      "qty": Decimal(1), "rate": _m(inv.service_charge), "amount": _m(inv.service_charge),
                                      "role": "markup"})
                # A location invoice is in ONE currency (a batch has a USD invoice and an NGN invoice), so
                # its lines take the invoice's currency. Older lines can say USD on an NGN invoice.
                elif inv.kind == "RIG_RATE":
                    for li in LocationInvoiceRateLine.objects.filter(location_invoice_id=inv.id).order_by("id"):
                        lines.append({**base, "lineRef": f"RATE:{li.id}", "description": li.rate_name, "unit": "days", "currency": inv.currency or li.currency,
                                      "qty": _d(li.billable_days), "rate": _d(li.daily_rate), "amount": _m(li.amount), "role": ""})
                else:
                    for li in LocationInvoiceCateringLine.objects.filter(location_invoice_id=inv.id).order_by("id"):
                        lines.append({**base, "lineRef": f"CATERING:{li.id}", "description": li.category, "unit": "", "currency": inv.currency or li.currency,
                                      "qty": _d(li.quantity), "rate": _d(li.unit_price), "amount": _m(li.amount), "role": ""})
    order = {s.id: n for n, s in enumerate(ses)}
    lines.sort(key=lambda x: order.get(x["seId"], 0))
    return ses, lines


# ---------------------------------------------------------------- matching and the comparison


def _match(billed: dict, allowed: list[dict]):
    """
    The rate is the same on the WCC, the SE and the invoice; only the units change (2.4 days on the
    WCC, 3.5 on the SE and its invoice). So a billed line goes to the WCC line with the same rate in
    the same currency; the description only decides between lines that share a rate. A line whose
    rate is on no WCC line is matched by description only when that is near certain (then flagged
    as a rate change), else it is "not on the WCC".
    """
    same_cur = [a for a in allowed if a["currency"] == billed["currency"]]

    def likeness(a):
        score = SequenceMatcher(None, _norm(a["description"]), _norm(billed["description"])).ratio()
        if a["role"] == "markup" and billed["role"] == "markup":
            score += 1
        return score

    same_rate = [a for a in same_cur if a["rate"] and _same_rate(billed["rate"], a["rate"])]
    if same_rate:
        return max(same_rate, key=likeness)
    markup = [a for a in same_cur if a["role"] == "markup" and billed["role"] == "markup"]
    if markup:
        return markup[0]
    # a rate change is matched by description only when the rates are close (never $39.60 against N38,813)
    near = [a for a in same_cur if a["rate"] and billed["rate"] and Decimal("0.5") <= billed["rate"] / a["rate"] <= Decimal("2")]
    # lines priced as one amount (no rate, or 1 x the amount on both): the same line by description,
    # whatever the amount (5 million on the WCC, 6 million on the invoice)
    lump = [a for a in same_cur if not a["rate"] or (a["qty"] == 1 and billed["qty"] == 1)]
    best = max(near + [a for a in lump if a not in near], key=likeness, default=None)
    return best if best is not None and likeness(best) >= 0.85 else None


def line_links(doc) -> dict:
    """{line_ref: doc line key ("" = not on the doc)} chosen by people for this WCC / PFI."""
    from api.models import InvoiceLineLink

    return dict(InvoiceLineLink.objects.filter(doc_kind=doc.kind, doc_id=doc.id).values_list("line_ref", "doc_line_key"))


def compare(doc) -> dict:
    allowed = doc_lines(doc)
    ses, billed = billed_lines(doc)
    by_key = {a["key"]: a for a in allowed}
    links = line_links(doc)
    on_line = defaultdict(list)
    unmatched = []
    for b in billed:
        ref = b.get("lineRef")
        if ref in links:  # a person said which line this is
            a = by_key.get(links[ref]) if links[ref] else None
            b["linkedByHand"] = True
            if a is not None and a["currency"] != b["currency"]:
                a = None  # an invoice line can only bill a WCC line in its own currency
        else:
            a = _match(b, allowed)
        b["matchedKey"] = a["key"] if a else ""
        (on_line[a["key"]] if a else unmatched).append(b)

    rows, suggestions = [], []
    for a in allowed:
        got = on_line.get(a["key"], [])
        billed_qty = sum((b["qty"] for b in got), ZERO)
        billed_amount = sum((b["amount"] for b in got), ZERO)
        diff = billed_amount - a["amount"]
        extra_qty = billed_qty - a["qty"]
        billed_rate = (billed_amount / billed_qty) if billed_qty else ZERO
        if abs(diff) <= TOLERANCE:
            state = "MATCH"
        elif diff > 0:
            state = "EXCESS"
        else:
            state = "SHORT" if got else "NOT_BILLED"
        # per SE: who used the allowance, who went past it
        left_qty, per_se = a["qty"], []
        if a["role"] == "markup":  # markup follows the lines it is on: compare amounts, not units
            if got and diff > TOLERANCE:
                last = got[-1]
                suggestions.append(_suggest(doc, a, last, "OTHER", None, None, diff,
                                            note=f"markup billed {_q(billed_amount)} against {_q(a['amount'])} on the {doc.kind}"))
            got_iter = []
        else:
            got_iter = got
        for b in got:
            if a["role"] == "markup":
                per_se.append({"seId": b["seId"], "seNumber": b["seNumber"], "invoiceNumber": b["invoiceNumber"],
                               "lineRef": b.get("lineRef"), "byHand": bool(b.get("linkedByHand")), "description": b["description"],
                               "qty": _f(b["qty"]), "rate": _f(b["rate"]), "amount": _f(b["amount"]), "extraQty": 0.0})
        for b in got_iter:
            use = min(b["qty"], max(left_qty, ZERO))
            left_qty -= use
            over_qty = b["qty"] - use
            over_rate = (b["rate"] - a["rate"]) if a["rate"] and b["rate"] > a["rate"] and not _same_rate(b["rate"], a["rate"]) else ZERO
            per_se.append({"seId": b["seId"], "seNumber": b["seNumber"], "invoiceNumber": b["invoiceNumber"],
                               "lineRef": b.get("lineRef"), "byHand": bool(b.get("linkedByHand")), "description": b["description"],
                           "qty": _f(b["qty"]), "rate": _f(b["rate"]), "amount": _f(b["amount"]),
                           "extraQty": _f(over_qty.quantize(QTY))})
            if over_qty > 0 and a["rate"]:
                amount = _m(over_qty * a["rate"])
                if amount > TOLERANCE:
                    suggestions.append(_suggest(doc, a, b, "QTY", over_qty, a["rate"], amount,
                                                note=f"{_q(over_qty)} more than the {_q(a['qty'])} allowed"))
            if over_rate > 0:
                amount = _m(b["qty"] * over_rate)
                if amount > TOLERANCE:
                    lump = a["qty"] == 1 and b["qty"] == 1  # one amount on the line: billed more on it
                    suggestions.append(_suggest(doc, a, b, "AMOUNT" if lump else "RATE", None if lump else b["qty"],
                                                None if lump else over_rate, amount,
                                                note=(f"billed {_q(b['amount'])} on this line against {_q(a['amount'])} on the {doc.kind}"
                                                      if lump else f"billed at {_q(b['rate'])} instead of {_q(a['rate'])}")))
        # Every line billed above the WCC is explained ON THAT LINE: units above the WCC first, and
        # whatever the units don't cover (a line billed by amount, e.g. 6 million against 5 million)
        # as "billed more on the line", on the SE whose invoice went past the line's value.
        if a["role"] != "markup" and got and diff > TOLERANCE:
            shown = sum((_d(x["amount"]) for x in suggestions
                         if x["wccLineId"] == a["wccLineId"] and x["currency"] == a["currency"]
                         and x["docId"] == doc.id and x["reason"] in ("QTY", "RATE", "AMOUNT")
                         and (a["wccLineId"] is not None or x["component"] == a["description"])), ZERO)
            rest = _m(diff - shown)
            if rest > TOLERANCE:
                spent, past = ZERO, got[-1]
                for b in got:  # the SE whose invoice takes the line past its value
                    spent += b["amount"]
                    if spent > a["amount"] + TOLERANCE:
                        past = b
                        break
                suggestions.append(_suggest(doc, a, past, "AMOUNT", None, None, rest,
                                            note=f"billed {_q(billed_amount)} on this line against {_q(a['amount'])} on the {doc.kind}"))
        rows.append({
            "key": a["key"], "wccLineId": a["wccLineId"], "description": a["description"], "unit": a["unit"],
            "currency": a["currency"], "allowedQty": _f(a["qty"]), "allowedRate": _f(a["rate"]),
            "allowedAmount": _f(a["amount"]), "billedQty": _f(billed_qty), "billedRate": _f(_m(billed_rate)),
            "billedAmount": _f(billed_amount), "extraQty": _f(extra_qty.quantize(QTY)), "difference": _f(_m(diff)),
            "state": state, "billedBy": per_se, "coveredIn": 0.0, "coveredOut": 0.0, "coveredBy": [],
        })
    covers = _apply_covers(doc, rows, suggestions)
    for b in unmatched:
        suggestions.append(_suggest(doc, None, b, "NOT_ON_DOC", b["qty"], b["rate"], b["amount"],
                                    note=f"billed on {b['invoiceNumber']}, no matching {doc.kind} line"))
    return {
        "lines": rows,
        "notOnDoc": [{"lineRef": b.get("lineRef"), "byHand": bool(b.get("linkedByHand")),
                      "seId": b["seId"], "seNumber": b["seNumber"], "invoiceNumber": b["invoiceNumber"],
                      "description": b["description"], "unit": b["unit"], "currency": b["currency"], "qty": _f(b["qty"]),
                      "rate": _f(b["rate"]), "amount": _f(b["amount"])} for b in unmatched],
        "suggestions": suggestions,
        "ses": [{"id": s.id, "seNumber": s.se_number} for s in ses],
        "covers": covers,
        # every invoice line, which WCC / PFI line it is counted on, and whether a person chose that
        "invoiceLines": [{"lineRef": b.get("lineRef"), "seId": b["seId"], "seNumber": b["seNumber"],
                          "invoiceNumber": b["invoiceNumber"], "description": b["description"], "currency": b["currency"],
                          "qty": _f(b["qty"]), "rate": _f(b["rate"]), "amount": _f(b["amount"]),
                          "matchedKey": b.get("matchedKey", ""), "byHand": bool(b.get("linkedByHand"))}
                         for b in billed],
        "docLines": [{"key": a["key"], "description": a["description"], "currency": a["currency"],
                      "rate": _f(a["rate"]), "qty": _f(a["qty"])} for a in allowed],
    }


def _cover_rows(doc):
    from api.models import LineCover

    return list(LineCover.objects.filter(doc_kind=doc.kind, doc_id=doc.id, removed_at__isnull=True).order_by("id"))


def _line_free(row, suggestions) -> Decimal:
    """Excess still on a line (after earlier covers)."""
    return sum((_d(x["amount"]) for x in suggestions if x.get("lineKey") == row["key"]), ZERO)


def _line_gap(row) -> Decimal:
    """What a line still needs: the WCC amount not billed on it and not yet covered."""
    gap = _d(row["allowedAmount"]) - _d(row["billedAmount"]) - _d(row["coveredIn"])
    return gap if gap > TOLERANCE else ZERO


def _apply_covers(doc, rows, suggestions) -> list:
    """Apply the covers people chose, in the order they were made. Each one is capped by the excess
    still free on its line and by what the covered line still needs. Changes rows and suggestions."""
    by_key = {r["key"]: r for r in rows}
    out = []
    for c in _cover_rows(doc):
        frm, to = by_key.get(c.from_key), by_key.get(c.to_key)
        applied, by_se, problem = ZERO, [], ""
        if frm is None or to is None:
            problem = f"One of the lines is no longer on the {doc.kind}."
        else:
            applied = max(min(_d(c.amount), _line_free(frm, suggestions), _line_gap(to)), ZERO)
            applied = _m(applied)
            left = applied
            mine = [x for x in suggestions if x.get("lineKey") == c.from_key]
            for x in reversed(mine):  # the latest SE went past the line last, so its excess goes first
                if left <= 0:
                    break
                take = min(_d(x["amount"]), left)
                left -= take
                x["amount"] = _f(_m(_d(x["amount"]) - take))
                if x.get("unitRate") and x.get("excessQty") is not None:
                    x["excessQty"] = _f((_d(x["amount"]) / _d(x["unitRate"])).quantize(QTY))
                x["note"] = (x.get("note") or "") + f"; {_q(take)} used to cover {to['description']}"
                by_se.append({"seId": x["seId"], "seNumber": x["seNumber"], "amount": _f(_m(take))})
            suggestions[:] = [x for x in suggestions if _d(x["amount"]) > TOLERANCE or x.get("lineKey") is None]
            frm["coveredOut"] = _f(_d(frm["coveredOut"]) + applied)
            to["coveredIn"] = _f(_d(to["coveredIn"]) + applied)
            to["coveredBy"].append({"coverId": c.id, "fromKey": c.from_key, "fromDescription": frm["description"],
                                    "amount": _f(applied), "bySe": by_se})
            if _d(to["billedAmount"]) + _d(to["coveredIn"]) >= _d(to["allowedAmount"]) - TOLERANCE:
                to["state"] = "COVERED" if to["state"] in ("SHORT", "NOT_BILLED") else to["state"]
            if frm["state"] == "EXCESS" and _line_free(frm, suggestions) <= TOLERANCE:
                frm["state"] = "USED"  # all its excess went to other lines
            if applied < _d(c.amount) - TOLERANCE:
                problem = f"Only {c.currency} {_q(applied)} of {_q(c.amount)} could be used: the line has less excess, or the other line needs less."
        out.append({"id": c.id, "fromKey": c.from_key, "toKey": c.to_key,
                    "fromDescription": frm["description"] if frm else "", "toDescription": to["description"] if to else "",
                    "currency": c.currency, "amount": _f(c.amount), "applied": _f(applied), "bySe": by_se,
                    "note": c.note, "problem": problem, "createdAt": c.created_at.isoformat()})
    return out


def add_cover(doc, from_key: str, to_key: str, amount, note: str = "", user=None):
    """Excess on line from_key covers line to_key (same document, same currency)."""
    from api.models import LineCover

    if from_key == to_key:
        raise ApiError("Pick two different lines.", 400)
    cmp_ = compare(doc)
    rows = {r["key"]: r for r in cmp_["lines"]}
    frm, to = rows.get(from_key), rows.get(to_key)
    if frm is None or to is None:
        raise ApiError(f"That line is not on this {doc.kind}.", 400)
    if frm["currency"] != to["currency"]:
        raise ApiError(f"Both lines must be in the same currency ({frm['currency']} line picked first).", 400)
    free, gap = _line_free(frm, cmp_["suggestions"]), _line_gap(to)
    if free <= TOLERANCE:
        raise ApiError(f'"{frm["description"]}" has no excess left to use.', 400)
    if gap <= TOLERANCE:
        raise ApiError(f'"{to["description"]}" is already fully invoiced or covered.', 400)
    amount = _m(amount) if amount not in (None, "") else _m(min(free, gap))
    if amount <= 0:
        raise ApiError("The amount must be above zero.", 400)
    most = _m(min(free, gap))
    if amount > most + TOLERANCE:
        raise ApiError(f"At most {frm['currency']} {most:,.2f} can be used here "
                       f"(excess free on the line: {free:,.2f}; still needed on the other line: {gap:,.2f}).", 400)
    c = LineCover.objects.create(doc_kind=doc.kind, doc_id=doc.id, from_key=from_key, to_key=to_key,
                                 currency=frm["currency"], amount=amount, note=(note or "").strip(),
                                 created_by_user_id=str(getattr(user, "id", "") or ""))
    for x in [x for x in cmp_["suggestions"] if x.get("lineKey") == from_key][-1:]:
        rc.log(x["seId"], "EXCESS_COVERS_LINE",
               f"{frm['currency']} {amount:,.2f} of the excess on {frm['description']} covers {to['description']}", user)
    return c


def remove_cover(doc, cover_id: int, user=None):
    from api.models import LineCover

    c = LineCover.objects.filter(id=cover_id, doc_kind=doc.kind, doc_id=doc.id, removed_at__isnull=True).first()
    if c is None:
        raise ApiError("That cover was not found.", 404)
    c.removed_at = timezone.now()
    c.save(update_fields=["removed_at"])


def line_excess(doc) -> dict | None:
    """
    {"excess": {se_id: {currency: Decimal}}, "hasLines": {(se_id, currency)}}: each SE's excess, added up line by line (what it billed above the
    WCC / PFI on each line, plus lines billed that are not on it). None when the document has no
    lines to compare (then the totals decide). Lines billed below the WCC do not cancel another
    line's excess: the short line is simply still to be billed.
    """
    if not doc_lines(doc):
        return None
    cmp_ = compare(doc)
    out = defaultdict(lambda: {"USD": ZERO, "NGN": ZERO})
    for x in cmp_["suggestions"]:
        out[x["seId"]][x["currency"]] += _d(x["amount"])
    has_lines = {(b["seId"], r["currency"]) for r in cmp_["lines"] for b in r["billedBy"]}
    has_lines |= {(b["seId"], b["currency"]) for b in cmp_["notOnDoc"]}
    return {"excess": out, "hasLines": has_lines}


def set_line_link(doc, line_ref: str, doc_line_key, user=None) -> None:
    """doc_line_key: a WCC / PFI line key, "" = not on the document, None = back to automatic."""
    from api.models import InvoiceLineLink

    _, billed = billed_lines(doc)
    line = next((b for b in billed if b.get("lineRef") == line_ref), None)
    if line is None:
        raise ApiError("That invoice line is not on an SE of this document.", 400)
    if doc_line_key is None:
        InvoiceLineLink.objects.filter(doc_kind=doc.kind, doc_id=doc.id, line_ref=line_ref).delete()
        return
    if doc_line_key:
        target = next((a for a in doc_lines(doc) if a["key"] == doc_line_key), None)
        if target is None:
            raise ApiError(f"That line is not on this {doc.kind}.", 400)
        if target["currency"] != line["currency"]:
            raise ApiError(f"This is a {line['currency']} invoice line: pick a {line['currency']} line of the {doc.kind}.", 400)
    InvoiceLineLink.objects.update_or_create(
        doc_kind=doc.kind, doc_id=doc.id, line_ref=line_ref,
        defaults={"doc_line_key": doc_line_key, "set_by_user_id": str(getattr(user, "id", "") or "")},
    )


def _q(v) -> str:
    v = _d(v).normalize()
    return f"{v:,f}" if v == v.to_integral() else f"{v:,.4f}".rstrip("0").rstrip(".")


def _suggest(doc, a, b, reason, qty, rate, amount, note=""):
    unit = (a or {}).get("unit") or b.get("unit") or ""
    return {
        "seId": b["seId"], "seNumber": b["seNumber"], "invoiceNumber": b["invoiceNumber"],
        "docKind": doc.kind, "docId": doc.id, "wccLineId": (a or {}).get("wccLineId"), "lineKey": (a or {}).get("key"),
        "component": (a or b)["description"], "reason": reason, "reasonLabel": REASONS[reason],
        "currency": b["currency"], "unit": unit,
        "allowedQty": _f(a["qty"]) if a else None, "billedQty": _f(b["qty"]),
        "excessQty": None if qty is None else _f(_d(qty).quantize(QTY)), "unitRate": None if rate is None else _f(rate),
        "amount": _f(_m(amount)), "note": note,
    }


# ---------------------------------------------------------------- the log


def item_json(x: SeExcessItem, se_numbers=None) -> dict:
    return {
        "id": x.id, "seId": x.se_id, "seNumber": (se_numbers or {}).get(x.se_id), "docKind": x.doc_kind, "docId": x.doc_id,
        "wccLineId": x.wcc_line_id, "component": x.component, "reason": x.reason, "reasonLabel": REASONS.get(x.reason, x.reason),
        "currency": x.currency, "unit": x.unit, "allowedQty": _f(x.allowed_qty), "billedQty": _f(x.billed_qty),
        "excessQty": _f(x.excess_qty), "unitRate": _f(x.unit_rate), "amount": float(x.amount), "note": x.note,
        "createdAt": x.created_at.isoformat(), "removedAt": x.removed_at.isoformat() if x.removed_at else None,
    }


def items_for(doc_kind, doc_id, include_removed=False) -> list:
    qs = SeExcessItem.objects.filter(doc_kind=doc_kind, doc_id=doc_id)
    if not include_removed:
        qs = qs.filter(removed_at__isnull=True)
    rows = list(qs.order_by("se_id", "id"))
    numbers = dict(ServiceEntry.objects.filter(id__in={r.se_id for r in rows}).values_list("id", "se_number"))
    return [item_json(r, numbers) for r in rows]


def breakdown(doc) -> dict:
    """The comparison, the suggestions not yet logged, the log, and how much of the excess it explains."""
    view = rc.compute([doc])[(doc.kind, doc.id)]
    cmp_ = compare(doc)
    logged = items_for(doc.kind, doc.id)
    keys = invoiced_keys(cmp_)
    for x in logged:
        x["invoiced"] = is_invoiced(x, keys)  # False: logged on a line the SE never billed: not counted
    logged = [x for x in logged if x["invoiced"]] + [x for x in logged if not x["invoiced"]]
    done = {(x["seId"], x["wccLineId"], x["component"].strip().lower(), x["reason"], x["currency"]) for x in logged}
    for s in cmp_["suggestions"]:
        s["logged"] = (s["seId"], s["wccLineId"], s["component"].strip().lower(), s["reason"], s["currency"]) in done
    logged_total = defaultdict(float)
    for x in logged:
        if x["invoiced"]:
            logged_total[x["currency"]] += x["amount"]
    suggested_total = defaultdict(float)
    for s in cmp_["suggestions"]:
        suggested_total[s["currency"]] += s["amount"]
    per_se_logged = defaultdict(lambda: defaultdict(float))
    for x in logged:
        if x["invoiced"]:
            per_se_logged[x["seId"]][x["currency"]] += x["amount"]
    return {
        **cmp_, "logged": logged,
        "excess": view["excessGenerated"],
        "explained": {c: round(logged_total.get(c, 0.0), 2) for c in rc.CURRENCIES},
        "suggestedTotal": {c: round(suggested_total.get(c, 0.0), 2) for c in rc.CURRENCIES},
        "perSe": [{"seId": s["id"], "seNumber": s["seNumber"], "excess": s["excess"],
                   "explained": {c: round(per_se_logged[s["id"]].get(c, 0.0), 2) for c in rc.CURRENCIES}}
                  for s in view["ses"]],
    }


def invoiced_keys(cmp_) -> tuple[set, set]:
    """What the SEs actually billed on their invoices: ({(se id, WCC line id, currency)}, {(se id, currency)}).
    Only a line an SE billed on an invoice can carry that SE's excess."""
    lines, ses = set(), set()
    for r in cmp_["lines"]:
        for b in r["billedBy"]:
            lines.add((b["seId"], r["wccLineId"], r["currency"]))
            ses.add((b["seId"], r["currency"]))
    for b in cmp_["notOnDoc"]:
        ses.add((b["seId"], b["currency"]))
    return lines, ses


def is_invoiced(x: dict, keys) -> bool:
    lines, ses = keys
    if x.get("wccLineId"):
        return (x["seId"], x["wccLineId"], x["currency"]) in lines
    return (x["seId"], x["currency"]) in ses


def _check_se(doc, se_id) -> ServiceEntry:
    se = ServiceEntry.objects.filter(id=se_id).first()
    if not se or getattr(se, rc._own_field(doc.kind)) != doc.id:
        raise ApiError(f"That SE was not issued against this {doc.kind}.", 400)
    return se


def save_item(doc, body: dict, user=None, item: SeExcessItem | None = None) -> SeExcessItem:
    se = _check_se(doc, body["seId"])
    if body.get("wccLineId") and doc.kind == "WCC" and not WccLineItem.objects.filter(id=body["wccLineId"], wcc_id=doc.id).exists():
        raise ApiError("That line is not on this WCC.", 400)
    keys = invoiced_keys(compare(doc))
    if not any(k[0] == se.id for k in keys[1]):
        raise ApiError(f"SE {se.se_number} has no invoice yet. Only lines billed on an invoice can have an excess.", 400)
    if not is_invoiced({"seId": se.id, "wccLineId": body.get("wccLineId"), "currency": body["currency"]}, keys):
        if body.get("wccLineId"):
            raise ApiError(f"SE {se.se_number} did not bill this {doc.kind} line in {body['currency']} on any invoice, "
                           "so it can't have an excess on it.", 400)
        raise ApiError(f"SE {se.se_number} has no {body['currency']} invoice, so it can't have a {body['currency']} excess.", 400)
    qty, rate = body.get("excessQty"), body.get("unitRate")
    amount = body.get("amount")
    if amount in (None, ""):
        if qty in (None, "") or rate in (None, ""):
            raise ApiError("Enter the extra quantity and the unit rate, or the amount.", 400)
        amount = _d(qty) * _d(rate)
    amount = _m(amount)
    if amount <= 0:
        raise ApiError("The excess amount must be above zero.", 400)
    x = item or SeExcessItem(doc_kind=doc.kind, doc_id=doc.id, created_by_user_id=str(getattr(user, "id", "") or ""))
    x.se_id = se.id
    x.wcc_line_id = body.get("wccLineId") or None
    x.component = (body.get("component") or "").strip() or "Excess"
    x.reason = body.get("reason") or "OTHER"
    x.currency = body["currency"]
    x.unit = (body.get("unit") or "").strip()[:40]
    x.allowed_qty = body.get("allowedQty")
    x.billed_qty = body.get("billedQty")
    x.excess_qty = qty if qty not in ("",) else None
    x.unit_rate = rate if rate not in ("",) else None
    x.amount = amount
    x.note = body.get("note") or ""
    x.updated_at = timezone.now() if item else None
    x.save()
    rc.log(se.id, "EXCESS_EXPLAINED" if not item else "EXCESS_EXPLAINED_EDIT",
           f"{x.component}: {_q(x.excess_qty or 0)} {x.unit} x {x.currency} {_q(x.unit_rate or 0)} = {x.currency} {x.amount:,.2f}",
           user)
    return x


def remove_item(x: SeExcessItem, user=None):
    x.removed_at = timezone.now()
    x.save(update_fields=["removed_at"])
    rc.log(x.se_id, "EXCESS_EXPLAINED_REMOVED", f"{x.component}: {x.currency} {x.amount:,.2f}", user)

