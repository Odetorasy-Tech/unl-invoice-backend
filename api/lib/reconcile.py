"""
WCC <-> SE reconciliation.

Every SE belongs to (at most) one WCC, its own. Covering is recorded
explicitly, one SeCoverage row per "this much of SE x covers this much of WCC y":

- DIRECT: an SE covers part or all of its own WCC.
- EXCESS: only what an SE has left once its own WCC is fully covered. It can
  cover another WCC, which is then paid on arrival (no invoice expected).
- One currency can cover the other at the WCC's exchange rate (naira per
  dollar): the WCC's saved rate, else its location's current rate.
- A WCC is never covered beyond what it needs, and an SE is never used beyond
  its amount. Reversing keeps the row, so the history stays.

What a WCC needs in each currency comes from its currency split
(wcc_currency.allocation).
"""
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from api.lib import service_entries as se_lib
from api.lib import wcc_currency
from api.lib.errors import ApiError
from api.models import Location, SeCoverage, ServiceEntry, Wcc, WccExcessApplication

ZERO = Decimal(0)
CENT = Decimal("0.01")
CURRENCIES = ("USD", "NGN")


def _q(v) -> Decimal:
    return Decimal(str(v)).quantize(CENT, ROUND_HALF_UP)


def active(**filters):
    return SeCoverage.objects.filter(reversed_at__isnull=True, **filters)


# ---------------------------------------------------------------- balances


def se_amounts(se) -> dict:
    """The SE's value per currency: its own amount, else what its invoices billed before VAT."""
    invs = se_lib.invoices_by_se([se.se_number]).get(se.se_number, [])
    eff = se_lib.effective_amounts(se, invs)
    return {c: eff[c] or ZERO for c in CURRENCIES}


def se_balance(se, rows=None) -> dict:
    """{currency: {amount, used, left}} for one SE."""
    rows = rows if rows is not None else list(active(se_id=se.id))
    amounts = se_amounts(se)
    out = {}
    for c in CURRENCIES:
        used = sum((r.se_amount for r in rows if r.se_currency == c), ZERO)
        out[c] = {"amount": amounts[c], "used": used, "left": max(amounts[c] - used, ZERO)}
    return out


def wcc_balance(w, rows=None, legacy_rows=None) -> dict:
    """{currency: {needed, covered, direct, excess, legacy, outstanding}} for one WCC."""
    rows = rows if rows is not None else list(active(wcc_id=w.id))
    needed = wcc_currency.allocation(w)
    if legacy_rows is None:  # excess applied WCC-to-WCC before SE covers existed
        legacy_rows = list(WccExcessApplication.objects.filter(to_wcc_id=w.id))
    out = {}
    for c in CURRENCIES:
        direct = sum((r.wcc_amount for r in rows if r.wcc_currency == c and r.kind == "DIRECT"), ZERO)
        excess = sum((r.wcc_amount for r in rows if r.wcc_currency == c and r.kind == "EXCESS"), ZERO)
        legacy = sum((a.amount for a in legacy_rows if a.currency == c), ZERO)
        covered = direct + excess + legacy
        out[c] = {"needed": needed[c], "covered": covered, "direct": direct, "excess": excess, "legacy": legacy,
                  "outstanding": max(needed[c] - covered, ZERO)}
    return out


def fully_covered(bal) -> bool:
    return all(bal[c]["outstanding"] <= CENT for c in CURRENCIES)


def status(w, bal=None, has_se=None) -> str:
    """NO_SE | SE_UNRECONCILED | PARTLY_COVERED | COVERED | COVERED_BY_EXCESS"""
    bal = bal or wcc_balance(w)
    has_se = has_se if has_se is not None else ServiceEntry.objects.filter(wcc_id=w.id).exists()
    covered_any = any(bal[c]["covered"] > 0 for c in CURRENCIES)
    if not covered_any:
        return "SE_UNRECONCILED" if has_se else "NO_SE"
    if not fully_covered(bal):
        return "PARTLY_COVERED"
    if all(bal[c]["direct"] == 0 for c in CURRENCIES):
        return "COVERED_BY_EXCESS"  # paid on arrival: no invoice expected
    return "COVERED"


STATUS_LABELS = {
    "NO_SE": "No SE yet",
    "SE_UNRECONCILED": "SE not reconciled",
    "PARTLY_COVERED": "Partly covered",
    "COVERED": "Covered",
    "COVERED_BY_EXCESS": "Covered by excess (no invoice)",
}


def rate_for(w, locations=None) -> Decimal | None:
    """Naira per dollar for a WCC: its saved rate, else its location's current rate."""
    if w.fx_rate:
        return Decimal(w.fx_rate)
    if locations is not None:
        loc = locations.get(w.location_id)
    else:
        loc = Location.objects.filter(id=w.location_id).first() if w.location_id else None
    return Decimal(loc.exchange_rate) if loc and loc.exchange_rate else None


def convert(amount, from_cur, to_cur, rate) -> Decimal:
    amount = Decimal(str(amount))
    if from_cur == to_cur:
        return _q(amount)
    if not rate:
        raise ApiError("This WCC has no exchange rate (set one on its location), so one currency can't cover the other.", 400)
    return _q(amount * rate if (from_cur, to_cur) == ("USD", "NGN") else amount / rate)


# ---------------------------------------------------------------- cover / reverse


def cover(se, w, *, se_currency, wcc_currency_, amount, note="", user=None) -> SeCoverage:
    """
    Uses `amount` of the SE (in se_currency) to cover the WCC in wcc_currency_.
    DIRECT when the WCC is the SE's own; else EXCESS (only once the SE's own WCC is fully covered).
    """
    if se_currency not in CURRENCIES or wcc_currency_ not in CURRENCIES:
        raise ApiError("Currency must be USD or NGN.", 400)
    amount = _q(amount)
    if amount <= 0:
        raise ApiError("Enter an amount above zero.", 400)
    if not se.wcc_id:
        raise ApiError(f"SE {se.se_number} is not linked to its WCC yet. Link it (or create its WCC) first.", 400)
    kind = "DIRECT" if se.wcc_id == w.id else "EXCESS"
    with transaction.atomic():
        # lock both sides so two people can't use the same money at once
        ServiceEntry.objects.select_for_update().filter(id=se.id).first()
        Wcc.objects.select_for_update().filter(id=w.id).first()
        if kind == "EXCESS":
            own = Wcc.objects.filter(id=se.wcc_id).first()
            if own and not fully_covered(wcc_balance(own)):
                raise ApiError(
                    f"SE {se.se_number} has no excess yet: its own WCC {own.wcc_number or own.id} is not fully covered. "
                    "Cover that first.", 400)
        sb = se_balance(se)
        if amount > sb[se_currency]["left"] + CENT:
            raise ApiError(f"SE {se.se_number} has only {se_currency} {sb[se_currency]['left']:,.2f} left.", 400)
        if kind == "EXCESS":
            # excess moved the old way (WCC to WCC) still counts against the WCC's SEs
            legacy_out = sum((a.amount for a in WccExcessApplication.objects.filter(
                from_wcc_id=se.wcc_id, currency=se_currency)), ZERO)
            if legacy_out:
                pool = sum((se_balance(s)[se_currency]["left"] for s in ServiceEntry.objects.filter(wcc_id=se.wcc_id)), ZERO)
                free = max(pool - legacy_out, ZERO)
                if amount > free + CENT:
                    raise ApiError(f"Only {se_currency} {free:,.2f} of excess is free (some was used earlier on other WCCs).", 400)
        rate = rate_for(w) if se_currency != wcc_currency_ else None
        wcc_amount = convert(amount, se_currency, wcc_currency_, rate)
        wb = wcc_balance(w)
        outstanding = wb[wcc_currency_]["outstanding"]
        if outstanding <= 0:
            raise ApiError(f"WCC {w.wcc_number or w.id} is already fully covered in {wcc_currency_}.", 400)
        if wcc_amount > outstanding + CENT:
            raise ApiError(
                f"That covers {wcc_currency_} {wcc_amount:,.2f}, but WCC {w.wcc_number or w.id} only needs "
                f"{wcc_currency_} {outstanding:,.2f} more.", 400)
        return SeCoverage.objects.create(
            se_id=se.id, wcc_id=w.id, kind=kind, se_currency=se_currency, se_amount=amount,
            wcc_currency=wcc_currency_, wcc_amount=wcc_amount, fx_rate=rate, note=note or "",
            created_by_user_id=str(getattr(user, "id", "") or ""),
        )


def reverse(coverage: SeCoverage, user=None, reason=""):
    if coverage.reversed_at:
        raise ApiError("Already reversed.", 400)
    if coverage.kind == "DIRECT":
        # the SE's excess may already be in use elsewhere: undo those first
        if active(se_id=coverage.se_id, kind="EXCESS").exists():
            raise ApiError("This SE's excess is used on other WCCs. Reverse those first.", 400)
    coverage.reversed_at = timezone.now()
    coverage.reversed_by_user_id = str(getattr(user, "id", "") or "")
    coverage.reverse_reason = reason or ""
    coverage.save(update_fields=["reversed_at", "reversed_by_user_id", "reverse_reason"])


def coverage_json(r: SeCoverage, ses=None, wccs=None) -> dict:
    se = (ses or {}).get(r.se_id) or ServiceEntry.objects.filter(id=r.se_id).first()
    w = (wccs or {}).get(r.wcc_id) or Wcc.objects.filter(id=r.wcc_id).first()
    return {
        "id": r.id, "kind": r.kind, "seId": r.se_id, "seNumber": se.se_number if se else "",
        "wccId": r.wcc_id, "wccNumber": (w.wcc_number if w else "") or "",
        "seCurrency": r.se_currency, "seAmount": float(r.se_amount),
        "wccCurrency": r.wcc_currency, "wccAmount": float(r.wcc_amount),
        "fxRate": float(r.fx_rate) if r.fx_rate is not None else None, "note": r.note,
        "createdAt": r.created_at.isoformat(), "reversedAt": r.reversed_at.isoformat() if r.reversed_at else None,
        "reverseReason": r.reverse_reason,
    }


def _f(d: dict) -> dict:
    return {k: {kk: float(vv) for kk, vv in v.items()} for k, v in d.items()}


def wcc_view(w) -> dict:
    rows = list(SeCoverage.objects.filter(wcc_id=w.id).order_by("created_at"))
    live = [r for r in rows if not r.reversed_at]
    bal = wcc_balance(w, live)
    own = list(ServiceEntry.objects.filter(wcc_id=w.id).order_by("se_number"))
    return {
        "wccId": w.id,
        "status": status(w, bal, bool(own)),
        "statusLabel": STATUS_LABELS[status(w, bal, bool(own))],
        "balance": _f(bal),
        "fxRate": float(rate_for(w)) if rate_for(w) else None,
        "ownSes": [{"id": s.id, "seNumber": s.se_number, "balance": _f(se_balance(s))} for s in own],
        "coverages": [coverage_json(r) for r in reversed(rows)],
    }


def outstanding_totals(client_id=None) -> dict:
    """Total WCC value still not covered, per currency (and how many WCCs)."""
    qs = Wcc.objects.all()
    if client_id:
        qs = qs.filter(client_id=client_id)
    wccs = list(qs)
    ids = [w.id for w in wccs]
    by, legacy = {}, {}
    for r in active(wcc_id__in=ids):
        by.setdefault(r.wcc_id, []).append(r)
    for a in WccExcessApplication.objects.filter(to_wcc_id__in=ids):
        legacy.setdefault(a.to_wcc_id, []).append(a)
    tot = {c: ZERO for c in CURRENCIES}
    count = 0
    for w in wccs:
        b = wcc_balance(w, by.get(w.id, []), legacy.get(w.id, []))
        if not fully_covered(b):
            count += 1
        for c in CURRENCIES:
            tot[c] += b[c]["outstanding"]
    return {"USD": float(tot["USD"]), "NGN": float(tot["NGN"]), "wccs": count}


def balances(wccs) -> dict:
    """{wcc id: (balance, status)} for many WCCs in a few queries."""
    wccs = list(wccs)
    ids = [w.id for w in wccs]
    by, legacy = {}, {}
    for r in active(wcc_id__in=ids):
        by.setdefault(r.wcc_id, []).append(r)
    for a in WccExcessApplication.objects.filter(to_wcc_id__in=ids):
        legacy.setdefault(a.to_wcc_id, []).append(a)
    with_se = set(ServiceEntry.objects.filter(wcc_id__in=ids).values_list("wcc_id", flat=True))
    out = {}
    for w in wccs:
        b = wcc_balance(w, by.get(w.id, []), legacy.get(w.id, []))
        out[w.id] = (b, status(w, b, w.id in with_se))
    return out


def locations_for(wccs) -> dict:
    ids = {w.location_id for w in wccs if w.location_id}
    return {loc.id: loc for loc in Location.objects.filter(id__in=ids)}


def statuses(wccs) -> dict:
    """{wcc id: status} for many WCCs in a few queries."""
    return {k: v[1] for k, v in balances(wccs).items()}
