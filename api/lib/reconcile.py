"""
WCC / Pro Forma Invoice (PFI) <-> SE reconciliation.

Documents
  A WCC or a PFI ("doc"). What it needs per currency is its original value:
  a WCC's currency split (wcc_currency.allocation), a PFI's value when it was raised
  (invoices.pfi_value, kept after conversion; all parts of a split PFI added up).

Own SEs (automatic)
  Every SE is issued against one doc (service_entries.wcc_id or .pfi_id) and keeps that
  link for good. Only INVOICED SE value counts: what the SE's invoices billed before VAT.
  The doc's invoiced SEs fill it in SE order (SE date, then when recorded). Each SE gets:
    allocated  the part that covers its own doc
    excess     the rest (the SE that goes past the doc's value, and every SE after it)
  A fully covered doc still takes more SEs: they are all excess.
  One currency fills the other (dual docs) at the doc's exchange rate (WCC only).
  Differences of up to 1 (dollar or naira) count as exact.

Excess (by hand)
  Available excess of an SE = its excess - what is already used (active EXCESS rows).
  Covering another document in a currency takes the SE's excess in THAT currency first; the rest
  comes from its other currency at the agreed rate (the location's rate, else the WCC's saved rate),
  and that part stays deducted from the other currency (use_excess_auto, settle). An SE's excess
  never fills its own document's shortfall in the other currency: SE units differ, rates do not.
  It can cover another doc of the SAME kind only: WCC excess -> WCC, PFI excess -> PFI.
  Each use is a SeCoverage row naming the source SE (so its own doc too) and the receiving
  doc. Reversing keeps the row. Excess is never used twice (rows are checked under a lock).

Statuses
  RAISED_SENT   no invoiced SE and nothing received yet
  PARTIAL_SE    some cover, but less than the doc's value
  FULLY_COVERED own invoiced SEs (plus excess received) equal the value
  EXCESS        own invoiced SEs are more than the value
  COVERED_BY_EXCESS  covered only by other SEs' excess (paid on arrival, no invoice)
"""
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from api.lib import service_entries as se_lib
from api.lib import wcc_currency
from api.lib.errors import ApiError
from api.models import (
    Invoice,
    Location,
    SeChange,
    SeCoverage,
    ServiceEntry,
    Wcc,
    WccExcessApplication,
    WccLineItem,
)

ZERO = Decimal(0)
CENT = Decimal("0.01")
TOLERANCE = Decimal(1)  # up to 1 dollar / naira off still counts as exact
CURRENCIES = ("USD", "NGN")
KINDS = ("WCC", "PFI")

STATUS_LABELS = {
    "RAISED_SENT": "Raised and sent",
    "PARTIAL_SE": "Partial SE",
    "FULLY_COVERED": "Fully covered",
    "EXCESS": "Excess",
    "COVERED_BY_EXCESS": "Covered by excess (no invoice)",
}


def _q(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(CENT, ROUND_HALF_UP)


def _zero():
    return {c: ZERO for c in CURRENCIES}


def active(**filters):
    return SeCoverage.objects.filter(reversed_at__isnull=True, **filters)


def log(se_id, action, detail="", user=None):
    SeChange.objects.create(se_id=se_id, action=action, detail=detail[:2000],
                            user_id=str(getattr(user, "id", "") or ""))


# ---------------------------------------------------------------- pure maths (tested without a database)


def convert(amount, from_cur, to_cur, rate) -> Decimal:
    amount = Decimal(str(amount))
    if from_cur == to_cur:
        return _q(amount)
    if not rate:
        raise ApiError("No exchange rate (set one on the WCC's location), so one currency can't cover the other.", 400)
    return _q(amount * Decimal(rate) if (from_cur, to_cur) == ("USD", "NGN") else amount / Decimal(rate))


def allocate(needed: dict, ses: list, rate=None) -> dict:
    """
    needed: {cur: Decimal}; ses: [(se_id, {cur: invoiced Decimal})] in SE order.
    Returns {"perSe": {se_id: {"allocated": {cur}, "excess": {cur}}}, "covered": {cur}, "left": {cur}}.
    The SE that goes past the value carries the excess, and every SE after it.
    """
    left = {c: _q(needed.get(c)) for c in CURRENCIES}
    per = {}
    for se_id, amounts in ses:
        alloc, excess = _zero(), _zero()
        for c in CURRENCIES:
            have = _q(amounts.get(c))
            if have <= 0:
                continue
            use = min(have, left[c])
            alloc[c] += use
            left[c] -= use
            have -= use
            other = "NGN" if c == "USD" else "USD"
            if have > 0 and left[other] > 0 and rate:  # dual doc: this currency fills the other
                fill = min(convert(have, c, other, rate), left[other])
                back = have if fill == convert(have, c, other, rate) else convert(fill, other, c, rate)
                alloc[c] += back
                left[other] -= fill
                have -= back
            excess[c] += max(have, ZERO)
        per[se_id] = {"allocated": alloc, "excess": excess}
    # within 1 of the value counts as exact: nothing left to cover, no excess
    for c in CURRENCIES:
        if left[c] <= TOLERANCE:
            left[c] = ZERO
    total_excess = {c: sum((p["excess"][c] for p in per.values()), ZERO) for c in CURRENCIES}
    for c in CURRENCIES:
        if total_excess[c] <= TOLERANCE:
            for p in per.values():
                p["allocated"][c] += p["excess"][c]
                p["excess"][c] = ZERO
    covered = {c: _q(needed.get(c)) - left[c] for c in CURRENCIES}
    return {"perSe": per, "covered": covered, "left": left}


def status_of(needed, own_invoiced_any, own_covered, received, left, excess_total) -> str:
    if not own_invoiced_any and not any(received[c] > 0 for c in CURRENCIES):
        return "RAISED_SENT"
    outstanding = {c: max(_q(needed[c]) - own_covered[c] - received[c], ZERO) for c in CURRENCIES}
    if any(outstanding[c] > TOLERANCE for c in CURRENCIES):
        return "PARTIAL_SE"
    if not own_invoiced_any:
        return "COVERED_BY_EXCESS"
    if any(excess_total[c] > TOLERANCE for c in CURRENCIES):
        return "EXCESS"
    return "FULLY_COVERED"


# ---------------------------------------------------------------- documents


def first_lines(wcc_ids) -> dict:
    """{wcc id: first line description}: what the screens name a WCC by when it has no description."""
    out = {}
    rows = WccLineItem.objects.filter(wcc_id__in=list(wcc_ids)).order_by("wcc_id", "id").values_list("wcc_id", "description")
    for wid, desc in rows:
        if wid not in out and (desc or "").strip():
            out[wid] = desc.strip()
    return out


def wcc_title(w, first_line=None) -> str:
    desc = (w.job_description or "").strip()
    if desc:
        return desc
    return first_line if first_line is not None else first_lines([w.id]).get(w.id, "")


class Doc:
    """A WCC or a PFI, with what it needs per currency."""

    def __init__(self, kind, obj, parts=None, locations=None, first_line=None):
        self.kind, self.obj = kind, obj
        self.id = obj.id
        self.client_id = obj.client_id
        if kind == "WCC":
            self.number = obj.wcc_number or f"WCC {obj.id}"
            self.needed = wcc_currency.allocation(obj)
            self.rate = rate_for(obj, locations)
            self.excess_rate = excess_rate_for(obj, locations)
            # A WCC priced in ONE currency and split for payment needs the rate: an SE paid in the other
            # currency covers it at that rate. A WCC priced in BOTH currencies (lines in USD and lines in
            # NGN) does not: each currency stands alone, so each has its own excess.
            self.cross_fill = bool(obj.value_currency in ("USD", "NGN") and obj.split_enabled)
            self.raised = obj.created_at.date().isoformat() if obj.created_at else None
            self.title = wcc_title(obj, first_line)
        else:
            parts = parts or [obj]
            self.number = obj.invoice_number
            self.needed = _zero()
            for p in parts:
                cur, value = pfi_value(p)
                self.needed[cur] += value
            self.rate = None
            self.excess_rate = None
            self.cross_fill = False
            self.raised = obj.invoice_date
            self.title = getattr(obj, "rig_well_name", "") or getattr(obj, "period", "") or ""

    def brief(self):
        return {"kind": self.kind, "id": self.id, "number": self.number, "clientId": self.client_id,
                "title": self.title, "raised": self.raised}


def pfi_value(inv):
    """(currency, value before VAT) of a PFI part: as raised, else as it is now. A split part is in the
    pro forma's own currency ("payable in NGN" only says how it is paid), so the parts add up to the
    whole pro forma in that currency."""
    if inv.is_split:
        value = inv.pfi_value if inv.pfi_value is not None else inv.split_amount
        if value is not None:
            return inv.currency, _q(value)
    if inv.pfi_value is not None:
        return inv.pfi_currency or inv.currency, _q(inv.pfi_value)
    return inv.currency, _q(Decimal(str(inv.total or 0)) - Decimal(str(inv.vat or 0)))


def pfi_parts(inv):
    if inv.is_split and inv.split_batch_id:
        return list(Invoice.all_objects.filter(split_batch_id=inv.split_batch_id).order_by("id"))
    return [inv]


def is_pfi(inv) -> bool:
    return bool(inv.is_proforma or inv.pfi_value is not None)


def pfi_leader(inv):
    """The PFI's id: the first part of a split PFI."""
    return pfi_parts(inv)[0]


def get_doc(kind, doc_id):
    if kind == "WCC":
        w = Wcc.objects.filter(id=doc_id).first()
        if not w:
            raise ApiError("WCC not found. Refresh the page.", 404)
        return Doc("WCC", w)
    if kind == "PFI":
        inv = Invoice.all_objects.filter(id=doc_id).first()
        if not inv or not is_pfi(inv):
            raise ApiError("Pro forma invoice not found. Refresh the page.", 404)
        lead = pfi_leader(inv)
        return Doc("PFI", lead, pfi_parts(lead))
    raise ApiError("Pick WCC or PFI.", 400)


def rate_for(w, locations=None) -> Decimal | None:
    """Naira per dollar for a WCC: its saved rate, else its location's current rate."""
    if w.fx_rate:
        return Decimal(w.fx_rate)
    loc = locations.get(w.location_id) if locations is not None else (
        Location.objects.filter(id=w.location_id).first() if w.location_id else None)
    return Decimal(loc.exchange_rate) if loc and loc.exchange_rate else None


def excess_rate_for(w, locations=None) -> Decimal | None:
    """The agreed rate (naira per dollar) for moving excess between currencies: the WCC's location's
    rate, else the rate saved on the WCC."""
    loc = locations.get(w.location_id) if locations is not None else (
        Location.objects.filter(id=w.location_id).first() if w.location_id else None)
    if loc and loc.exchange_rate:
        return Decimal(loc.exchange_rate)
    return Decimal(w.fx_rate) if w.fx_rate else None


def _rate_problem(doc) -> str:
    """Why a document has no exchange rate, in words."""
    if doc.kind != "WCC":
        return f"{doc.number} is a pro forma (no exchange rate)."
    w = doc.obj
    if not w.location_id:
        return f"{doc.number} has no location: pick its location on the WCC (Edit)."
    loc = Location.objects.filter(id=w.location_id).first()
    if not loc:
        return f"{doc.number}'s location no longer exists."
    return f"{doc.number}'s location {loc.name} has no rate: set it in Settings > Locations."


def locations_for(wccs) -> dict:
    ids = {w.location_id for w in wccs if w.location_id}
    return {loc.id: loc for loc in Location.objects.filter(id__in=ids)}


def _own_field(kind):
    return "wcc_id" if kind == "WCC" else "pfi_id"


def _target_filter(kind, ids):
    return {"target_kind": kind, f"{_own_field(kind)}__in": ids}


# ---------------------------------------------------------------- SE values


def _se_order(se):
    return (se.se_date.isoformat() if se.se_date else "9999", se.created_at.isoformat() if se.created_at else "", se.id)


def invoiced(se, invs) -> dict:
    """What the SE's invoices billed before VAT, per currency."""
    out = _zero()
    for i in invs:
        out[i["currency"]] += _q(i["beforeVat"])
    return out


# ---------------------------------------------------------------- full computation for many docs at once


def compute(docs: list) -> dict:
    """{(kind, id): view dict} for many docs in a few queries."""
    out = {}
    by_kind = defaultdict(list)
    for d in docs:
        by_kind[d.kind].append(d)
    for kind, group in by_kind.items():
        ids = [d.id for d in group]
        field = _own_field(kind)
        ses = list(ServiceEntry.objects.filter(**{f"{field}__in": ids}))
        invs = se_lib.invoices_by_se([s.se_number for s in ses])
        own_by_doc = defaultdict(list)
        for s in ses:
            own_by_doc[getattr(s, field)].append(s)
        se_ids = [s.id for s in ses]
        used_rows = list(active(se_id__in=se_ids, kind="EXCESS"))
        received_rows = list(active(kind="EXCESS", **_target_filter(kind, ids)))
        legacy_in, legacy_out = defaultdict(list), defaultdict(list)
        if kind == "WCC":
            for a in WccExcessApplication.objects.filter(to_wcc_id__in=ids):
                legacy_in[a.to_wcc_id].append(a)
            for a in WccExcessApplication.objects.filter(from_wcc_id__in=ids):
                legacy_out[a.from_wcc_id].append(a)
        for d in group:
            own = sorted(own_by_doc.get(d.id, []), key=_se_order)
            own_inv = {s.id: invoiced(s, invs.get(s.se_number, [])) for s in own}
            alloc = None
            if not d.cross_fill and any(own_inv[s.id][c] > 0 for s in own for c in CURRENCIES):
                alloc = allocate_by_lines(d, own, own_inv)
            if alloc is None:
                alloc = allocate(d.needed, [(s.id, own_inv[s.id]) for s in own], d.rate if d.cross_fill else None)
            received = _zero()
            for r in received_rows:
                if getattr(r, field) == d.id:
                    received[r.wcc_currency] += r.wcc_amount
            for a in legacy_in.get(d.id, []):
                received[a.currency] += a.amount
            se_views = []
            excess_total, used_total = _zero(), _zero()
            cross_all = []
            for s in own:
                p = alloc["perSe"][s.id]
                used = _zero()
                uses = [r for r in used_rows if r.se_id == s.id]
                for r in uses:
                    used[r.se_currency] += r.se_amount
                for c in CURRENCIES:
                    excess_total[c] += p["excess"][c]
                    used_total[c] += used[c]
                st_se = settle(p["excess"], used, d.excess_rate)
                cross = [f"{r.se_currency} {r.se_amount:,.2f} of this excess covered {r.wcc_currency} {r.wcc_amount:,.2f}"
                         f" at {r.fx_rate:,.2f} (its {r.wcc_currency} excess had run out)."
                         for r in uses if r.se_currency != r.wcc_currency and r.fx_rate]
                cross_all.extend(cross)
                se_invs = invs.get(s.se_number, [])
                se_views.append({
                    "id": s.id, "seNumber": s.se_number,
                    "received": s.se_date.isoformat() if s.se_date else None,
                    "recorded": s.created_at.isoformat() if s.created_at else None,
                    "invoicedOn": min((i["invoiceDate"] for i in se_invs if i.get("invoiceDate")), default=None),
                    "invoices": [{"documentType": i["documentType"], "id": i["id"], "invoiceNumber": i["invoiceNumber"],
                                  "currency": i["currency"], "beforeVat": i["beforeVat"]} for i in se_invs],
                    "value": _f1(se_lib.effective_amounts(s, se_invs)),
                    "invoicedValue": _f1(own_inv[s.id]),
                    "allocated": _f1(p["allocated"]),
                    "excess": _f1(p["excess"]),
                    "excessUsed": _f1(used),
                    "excessAvailable": _f1(st_se["available"]),
                    "excessCoveredOther": _f1(st_se["fromOther"]),
                    "excessOverUsed": _f1(st_se["overUsed"]),
                    "excessFlags": cross + _flags(st_se, d.excess_rate),
                })
            for a in legacy_out.get(d.id, []):  # excess moved WCC-to-WCC before SE-level tracking
                used_total[a.currency] += a.amount
            st_doc = settle(excess_total, used_total, d.excess_rate)
            own_covered = alloc["covered"]
            outstanding = {c: max(_q(d.needed[c]) - own_covered[c] - received[c], ZERO) for c in CURRENCIES}
            for c in CURRENCIES:
                if outstanding[c] <= TOLERANCE:
                    outstanding[c] = ZERO
            any_invoiced = any(v[c] > 0 for v in own_inv.values() for c in CURRENCIES)
            st = status_of(d.needed, any_invoiced, own_covered, received, alloc["left"], excess_total)
            total_value = _zero()
            for s in own:
                eff = se_lib.effective_amounts(s, invs.get(s.se_number, []))
                for c in CURRENCIES:
                    total_value[c] += _q(eff[c])
            out[(d.kind, d.id)] = {
                **d.brief(),
                "status": st, "statusLabel": STATUS_LABELS[st],
                "fxRate": float(d.rate) if d.rate else None,
                "originalValue": _f1(d.needed),
                "totalSeValue": _f1(total_value),
                "totalInvoicedSeValue": _f1({c: sum((v[c] for v in own_inv.values()), ZERO) for c in CURRENCIES}),
                "coveredByOwnSes": _f1(own_covered),
                "coveredByExcessReceived": _f1(received),
                "outstanding": _f1(outstanding),
                "excessGenerated": _f1(excess_total),
                "excessUtilised": _f1(used_total),
                "availableExcess": _f1(st_doc["available"]),
                "excessCoveredOther": _f1(st_doc["fromOther"]),
                "excessOverUsed": _f1(st_doc["overUsed"]),
                "excessFlags": cross_all + _flags(st_doc, d.excess_rate),
                "excessRate": float(d.excess_rate) if d.excess_rate else None,
                "seCount": len(own),
                "notInvoiced": sum(1 for s in own if not any(own_inv[s.id][c] for c in CURRENCIES)),
                "ses": se_views,
            }
    return out


def allocate_by_lines(d, own, own_inv) -> dict | None:
    """
    Excess decided line by line (an SE is raised from the WCC's own lines at the same rates, so excess
    is only ever a line billed above the WCC: more units, or more on the line). Each SE's excess is what
    it billed above the WCC on each line; the rest of what it invoiced covers the document.
    None (use the totals) when the document has no lines, or an invoiced SE has an invoice without
    lines in that currency (older invoices), so nothing is ever called excess without a line behind it.
    """
    from api.lib import excess_lines as xl

    le = xl.line_excess(d)
    if le is None:
        return None
    for s in own:
        for c in CURRENCIES:
            if own_inv[s.id][c] > 0 and (s.id, c) not in le["hasLines"]:
                return None
    left = {c: _q(d.needed.get(c)) for c in CURRENCIES}
    per = {}
    for s in own:
        alloc, excess = _zero(), _zero()
        for c in CURRENCIES:
            have = _q(own_inv[s.id][c])
            ex = min(_q(le["excess"].get(s.id, {}).get(c, ZERO)), have)
            if ex <= TOLERANCE:
                ex = ZERO
            cover = min(have - ex, max(left[c], ZERO))
            alloc[c], excess[c] = cover, ex
            left[c] -= cover
        per[s.id] = {"allocated": alloc, "excess": excess}
    for c in CURRENCIES:
        if left[c] <= TOLERANCE:
            left[c] = ZERO
    covered = {c: _q(d.needed.get(c)) - left[c] for c in CURRENCIES}
    return {"perSe": per, "covered": covered, "left": left}


def settle(excess: dict, used: dict, rate) -> dict:
    """
    What is left after the uses, per currency. A use takes its own currency first; any part of it
    beyond that currency's excess (old records, or excess that went down later) is taken from the
    other currency at the agreed rate. What still cannot be covered is "over-used" and flagged.
    """
    free = {c: _q(excess.get(c)) - _q(used.get(c)) for c in CURRENCIES}
    from_other, over = _zero(), _zero()
    for c in CURRENCIES:
        if free[c] >= -TOLERANCE:
            continue
        short = -free[c]
        free[c] = ZERO
        other = "NGN" if c == "USD" else "USD"
        if rate and free[other] > 0:
            need = convert(short, c, other, rate)
            take = min(need, free[other])
            free[other] -= take
            from_other[other] += take
            short = ZERO if take == need else short - convert(take, other, c, rate)
        if short > TOLERANCE:
            over[c] += short
    return {"available": {c: max(free[c], ZERO) for c in CURRENCIES}, "fromOther": from_other, "overUsed": over}


def _flags(settled, rate) -> list:
    out = []
    for c in CURRENCIES:
        if settled["fromOther"][c] > TOLERANCE:
            other = "NGN" if c == "USD" else "USD"
            out.append(f"{c} {settled['fromOther'][c]:,.2f} of this excess was used to cover {other}"
                       f" (at {rate:,.2f} naira per dollar).")
        if settled["overUsed"][c] > TOLERANCE:
            out.append(f"Over-used by {c} {settled['overUsed'][c]:,.2f}: more excess was used than there is."
                       " Press Reverse on the wrong move in the list of excess moves below.")
    return out


def _f1(d) -> dict:
    return {c: float(_q(d.get(c))) for c in CURRENCIES}


def view(doc) -> dict:
    v = compute([doc])[(doc.kind, doc.id)]
    rows = list(SeCoverage.objects.filter(kind="EXCESS").filter(
        se_id__in=[s["id"] for s in v["ses"]]).order_by("-created_at"))
    rows += list(SeCoverage.objects.filter(kind="EXCESS", **{"target_kind": doc.kind, _own_field(doc.kind): doc.id})
                 .order_by("-created_at"))
    seen, hist = set(), []
    for r in sorted(rows, key=lambda r: r.created_at, reverse=True):
        if r.id not in seen:
            seen.add(r.id)
            hist.append(r)
    v["excessMoves"] = [coverage_json(r) for r in hist]
    # moves made the old way (WCC to WCC, before SE-level tracking): shown with the others, each with
    # its own Reverse button, because they count against this WCC's excess too
    if doc.kind == "WCC":
        from django.db.models import Q

        olds = WccExcessApplication.objects.filter(Q(from_wcc_id=doc.id) | Q(to_wcc_id=doc.id)).order_by("-created_at")
        nums = dict(Wcc.objects.filter(id__in={x for a in olds for x in (a.from_wcc_id, a.to_wcc_id)})
                    .values_list("id", "wcc_number"))
        v["excessMoves"] += [{
            "id": a.id, "kind": "OLD", "seId": None, "seNumber": "",
            "source": {"kind": "WCC", "id": a.from_wcc_id, "number": nums.get(a.from_wcc_id) or f"WCC {a.from_wcc_id}", "title": ""},
            "target": {"kind": "WCC", "id": a.to_wcc_id, "number": nums.get(a.to_wcc_id) or f"WCC {a.to_wcc_id}", "title": ""},
            "seCurrency": a.currency, "seAmount": float(a.amount), "targetCurrency": a.currency,
            "targetAmount": float(a.amount), "fxRate": None, "note": a.note or "",
            "createdAt": a.created_at.isoformat(), "reversedAt": None, "reverseReason": "",
        } for a in olds]
    old = list(SeCoverage.objects.filter(kind="DIRECT", **({"wcc_id": doc.id} if doc.kind == "WCC" else {"pfi_id": doc.id})))
    v["oldManualCovers"] = [coverage_json(r) for r in old]
    return v


# ---------------------------------------------------------------- lists used elsewhere


def wcc_docs(wccs):
    wccs = list(wccs)
    locs = locations_for(wccs)
    lines = first_lines([w.id for w in wccs if not (w.job_description or "").strip()])
    return [Doc("WCC", w, locations=locs, first_line=lines.get(w.id, "")) for w in wccs]


def pfi_docs(client_id=None):
    qs = Invoice.all_objects.filter(is_proforma=True) | Invoice.all_objects.filter(pfi_value__isnull=False)
    if client_id:
        qs = qs.filter(client_id=client_id)
    seen, out = set(), []
    parts_by_batch = defaultdict(list)
    invs = list(qs.order_by("id"))
    for i in invs:
        if i.is_split and i.split_batch_id:
            parts_by_batch[i.split_batch_id].append(i)
    for i in invs:
        if i.is_split and i.split_batch_id:
            if i.split_batch_id in seen:
                continue
            seen.add(i.split_batch_id)
            parts = parts_by_batch[i.split_batch_id]
            out.append(Doc("PFI", parts[0], parts))
        else:
            out.append(Doc("PFI", i))
    return out


def statuses(wccs) -> dict:
    """{wcc id: status} for many WCCs."""
    return {k[1]: v["status"] for k, v in compute(wcc_docs(wccs)).items()}


def outstanding_totals(views) -> dict:
    tot = _zero()
    count = 0
    for v in views:
        if any(v["outstanding"][c] > 0 for c in CURRENCIES):
            count += 1
        for c in CURRENCIES:
            tot[c] += Decimal(str(v["outstanding"][c]))
    return {"USD": float(tot["USD"]), "NGN": float(tot["NGN"]), "docs": count}


# ---------------------------------------------------------------- using excess


def use_excess(se, target: Doc, *, se_currency, target_currency, amount, note="", user=None) -> SeCoverage:
    """Uses `amount` of the SE's available excess (se_currency) to cover `target` in target_currency."""
    if se_currency not in CURRENCIES or target_currency not in CURRENCIES:
        raise ApiError("Currency must be USD or NGN.", 400)
    amount = _q(amount)
    if amount <= 0:
        raise ApiError("Enter an amount above zero.", 400)
    source_kind = "WCC" if se.wcc_id else "PFI" if se.pfi_id else None
    if not source_kind:
        raise ApiError(f"SE {se.se_number} is not linked to the WCC or PFI it was issued against. Link it first.", 400)
    if source_kind != target.kind:
        raise ApiError(f"Excess from a {source_kind} can only cover another {source_kind}, not a {target.kind}.", 400)
    own_id = se.wcc_id if source_kind == "WCC" else se.pfi_id
    if own_id == target.id:
        raise ApiError("That is the SE's own document: its SEs count against it by themselves.", 400)
    with transaction.atomic():
        ServiceEntry.objects.select_for_update().filter(id=se.id).first()  # one use at a time per SE
        source = get_doc(source_kind, own_id)
        sv = compute([source])[(source.kind, source.id)]
        mine = next(x for x in sv["ses"] if x["id"] == se.id)
        free = _q(mine["excessAvailable"][se_currency])
        if amount > free + CENT:
            raise ApiError(f"SE {se.se_number} has {se_currency} {free:,.2f} of excess available.", 400)
        rate = None
        if se_currency != target_currency:
            # the receiving WCC's rate (its own, else its location's); else the rate of the SE's own WCC
            rate = target.rate or source.rate
            if not rate:
                raise ApiError(f"No exchange rate found, so {se_currency} can't cover {target_currency}. "
                               f"{_rate_problem(target)} {_rate_problem(source)}", 400)
        target_amount = convert(amount, se_currency, target_currency, rate)
        tv = compute([target])[(target.kind, target.id)]
        need = _q(tv["outstanding"][target_currency])
        if need <= 0:
            raise ApiError(f"{target.number} is already fully covered in {target_currency}.", 400)
        if target_amount > need + CENT:
            raise ApiError(f"That covers {target_currency} {target_amount:,.2f}, but {target.number} only needs "
                           f"{target_currency} {need:,.2f} more.", 400)
        row = SeCoverage.objects.create(
            se_id=se.id, target_kind=target.kind,
            wcc_id=target.id if target.kind == "WCC" else None, pfi_id=target.id if target.kind == "PFI" else None,
            kind="EXCESS", se_currency=se_currency, se_amount=amount, wcc_currency=target_currency,
            wcc_amount=target_amount, fx_rate=rate, note=note or "",
            created_by_user_id=str(getattr(user, "id", "") or ""),
        )
        log(se.id, "EXCESS_USED", f"{se_currency} {amount:,.2f} of excess covered {target.kind} {target.number}"
            f" ({target_currency} {target_amount:,.2f})", user)
        return row


def plan_use(se, target: Doc, target_currency: str, amount) -> dict:
    """
    How `amount` (in target_currency, what the other document needs) is taken from the SE's excess:
    the same currency first, then the rest from the other currency at the agreed rate.
    Returns {"parts": [(se_currency, se_amount, target_amount, rate)], "rate": ...} or raises.
    """
    if target_currency not in CURRENCIES:
        raise ApiError("Currency must be USD or NGN.", 400)
    amount = _q(amount)
    if amount <= 0:
        raise ApiError("Enter an amount above zero.", 400)
    source_kind = "WCC" if se.wcc_id else "PFI" if se.pfi_id else None
    if not source_kind:
        raise ApiError(f"SE {se.se_number} is not linked to the WCC or PFI it was issued against. Link it first.", 400)
    if source_kind != target.kind:
        raise ApiError(f"Excess from a {source_kind} can only cover another {source_kind}, not a {target.kind}.", 400)
    own_id = se.wcc_id if source_kind == "WCC" else se.pfi_id
    if own_id == target.id:
        raise ApiError("That is the SE's own document: its SEs count against it by themselves.", 400)
    source = get_doc(source_kind, own_id)
    sv = compute([source])[(source.kind, source.id)]
    mine = next(x for x in sv["ses"] if x["id"] == se.id)
    # never more than the SE has free, nor more than its document has free (older moves count there)
    free = {c: min(_q(mine["excessAvailable"][c]), _q(sv["availableExcess"][c])) for c in CURRENCIES}
    tv = compute([target])[(target.kind, target.id)]
    need = _q(tv["outstanding"][target_currency])
    if need <= 0:
        raise ApiError(f"{target.number} is already fully covered in {target_currency}.", 400)
    if amount > need + CENT:
        raise ApiError(f"{target.number} only needs {target_currency} {need:,.2f} more.", 400)
    other = "NGN" if target_currency == "USD" else "USD"
    same = min(free[target_currency], amount)
    parts = []
    if same > 0:
        parts.append((target_currency, same, same, None))
    rest = amount - same
    rate = None
    if rest > CENT:
        rate = target.excess_rate or source.excess_rate
        if free[other] <= 0:
            raise ApiError(f"SE {se.se_number} has only {target_currency} {free[target_currency]:,.2f} of excess"
                           f" and no {other} excess left.", 400)
        if not rate:
            raise ApiError(f"SE {se.se_number} has only {target_currency} {free[target_currency]:,.2f} of excess."
                           f" Its {other} excess can't cover the rest: no agreed rate. {_rate_problem(target)}", 400)
        take = convert(rest, target_currency, other, rate)
        if take > free[other] + CENT:
            can = free[target_currency] + convert(free[other], other, target_currency, rate)
            raise ApiError(f"SE {se.se_number} can cover at most {target_currency} {can:,.2f}"
                           f" ({target_currency} {free[target_currency]:,.2f} + {other} {free[other]:,.2f}"
                           f" at {rate:,.2f}).", 400)
        parts.append((other, take, _q(rest), rate))
    return {"parts": parts, "rate": rate, "free": free, "need": need}


def use_excess_auto(se, target: Doc, *, target_currency, amount, note="", user=None) -> list:
    """Covers `amount` of `target` (target_currency): this SE's same-currency excess first, then the
    other currency at the agreed rate. Each part is logged (SeCoverage) and stays deducted from the SE."""
    with transaction.atomic():
        ServiceEntry.objects.select_for_update().filter(id=se.id).first()  # one use at a time per SE
        plan = plan_use(se, target, target_currency, amount)
        rows = []
        for se_cur, se_amt, tgt_amt, rate in plan["parts"]:
            cross = se_cur != target_currency
            row = SeCoverage.objects.create(
                se_id=se.id, target_kind=target.kind,
                wcc_id=target.id if target.kind == "WCC" else None, pfi_id=target.id if target.kind == "PFI" else None,
                kind="EXCESS", se_currency=se_cur, se_amount=se_amt, wcc_currency=target_currency,
                wcc_amount=tgt_amt, fx_rate=rate,
                note=((note or "") + (f" [paid from {se_cur} at {rate:,.2f}: the {target_currency} excess "
                                      "had run out]" if cross else "")).strip(),
                created_by_user_id=str(getattr(user, "id", "") or ""),
            )
            log(se.id, "EXCESS_USED", f"{se_cur} {se_amt:,.2f} of excess covered {target.kind} {target.number}"
                f" ({target_currency} {tgt_amt:,.2f}{f' at {rate:,.2f}' if cross else ''})", user)
            rows.append(row)
        return rows


def reverse(coverage: SeCoverage, user=None, reason=""):
    if coverage.reversed_at:
        raise ApiError("Already reversed.", 400)
    coverage.reversed_at = timezone.now()
    coverage.reversed_by_user_id = str(getattr(user, "id", "") or "")
    coverage.reverse_reason = reason or ""
    coverage.save(update_fields=["reversed_at", "reversed_by_user_id", "reverse_reason"])
    log(coverage.se_id, "EXCESS_REVERSED", f"{coverage.se_currency} {coverage.se_amount:,.2f} back"
        + (f": {reason}" if reason else ""), user)


def _target(r):
    """(number, title) of the receiving document."""
    if r.target_kind == "PFI":
        inv = Invoice.all_objects.filter(id=r.pfi_id).first()
        return (inv.invoice_number if inv else f"PFI {r.pfi_id}"), ""
    w = Wcc.objects.filter(id=r.wcc_id).first()
    return ((w.wcc_number if w else "") or f"WCC {r.wcc_id}"), (wcc_title(w) if w else "")


def coverage_json(r: SeCoverage) -> dict:
    se = ServiceEntry.objects.filter(id=r.se_id).first()
    source = None
    if se:
        source = {"kind": "WCC", "id": se.wcc_id} if se.wcc_id else {"kind": "PFI", "id": se.pfi_id} if se.pfi_id else None
        if source:
            try:
                d = get_doc(source["kind"], source["id"])
                source["number"], source["title"] = d.number, d.title
            except ApiError:
                source["number"], source["title"] = "", ""
    return {
        "id": r.id, "kind": r.kind, "seId": r.se_id, "seNumber": se.se_number if se else "",
        "source": source,
        "target": {"kind": r.target_kind, "id": r.wcc_id if r.target_kind == "WCC" else r.pfi_id,
                   "number": _target(r)[0], "title": _target(r)[1]},
        "seCurrency": r.se_currency, "seAmount": float(r.se_amount),
        "targetCurrency": r.wcc_currency, "targetAmount": float(r.wcc_amount),
        "fxRate": float(r.fx_rate) if r.fx_rate is not None else None, "note": r.note,
        "createdAt": r.created_at.isoformat(), "reversedAt": r.reversed_at.isoformat() if r.reversed_at else None,
        "reverseReason": r.reverse_reason,
    }


# ---------------------------------------------------------------- one SE's story


def se_story(se) -> dict:
    """The five questions: issued against what, how much covered it, excess, where used, what is left."""
    kind = "WCC" if se.wcc_id else "PFI" if se.pfi_id else None
    out = {"id": se.id, "seNumber": se.se_number, "clientId": se.client_id, "poNumber": se.po_number,
           "issuedAgainst": None, "position": None}
    if kind:
        doc = get_doc(kind, se.wcc_id or se.pfi_id)
        v = compute([doc])[(doc.kind, doc.id)]
        out["issuedAgainst"] = {**doc.brief(), "status": v["status"], "statusLabel": v["statusLabel"],
                                "originalValue": v["originalValue"]}
        out["position"] = next((x for x in v["ses"] if x["id"] == se.id), None)
    out["excessUses"] = [coverage_json(r) for r in SeCoverage.objects.filter(se_id=se.id, kind="EXCESS").order_by("-created_at")]
    out["history"] = [{"action": c.action, "detail": c.detail, "at": c.created_at.isoformat()}
                      for c in SeChange.objects.filter(se_id=se.id).order_by("-created_at")[:200]]
    return out
