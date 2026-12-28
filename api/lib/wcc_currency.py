"""
WCC currency split.

A WCC is single or dual currency (value_currency):

  USD / NGN  the value is in that currency (its lines' total in it). Optionally
             split_percent of it is paid in the other currency, at the exchange
             rate (naira per 1 US dollar; the location's, unless typed on the WCC).
  BOTH       dual currency: the USD and NGN amounts are as on the lines (for
             example rates in both currencies, or reimbursable in one currency and
             mark-up in the other). No split.

Split examples:

    USD value, 20% to NGN:  USD = value x 80%,  NGN = value x 20% x rate
    NGN value, 20% to USD:  NGN = value x 80%,  USD = value x 20% / rate

The rate used and both amounts are saved on the WCC, so a later change of the
location's rate does not change it (unless the WCC is recalculated on purpose).
Older WCCs without a value currency keep their typed USD and NGN totals.
"""
from decimal import ROUND_HALF_UP, Decimal

from api.lib.errors import ApiError
from api.models import Location

ZERO = Decimal(0)
CENT = Decimal("0.01")
HUNDRED = Decimal(100)



def _today():
    """Today in the office's time zone (settings.TIME_ZONE)."""
    from django.utils import timezone

    return timezone.localdate()

def _d(v) -> Decimal:
    return Decimal(str(v)) if v not in (None, "") else ZERO


def split_amounts(value, value_currency, split_percent, rate):
    """{'USD': x, 'NGN': y} for a value in value_currency with split_percent to the other currency."""
    value, pct = _d(value), _d(split_percent)
    other = "NGN" if value_currency == "USD" else "USD"
    own = (value * (HUNDRED - pct) / HUNDRED).quantize(CENT, ROUND_HALF_UP)
    part = value * pct / HUNDRED
    if pct and not rate:
        raise ApiError("This WCC's location has no exchange rate. Set it in Settings > Locations first.", 400)
    converted = (part * _d(rate) if other == "NGN" else part / _d(rate)) if pct else ZERO
    return {value_currency: own, other: converted.quantize(CENT, ROUND_HALF_UP)}


def allocation(w) -> dict:
    """What must be covered on this WCC in each currency."""
    if w.value_currency:
        return {"USD": _d(w.alloc_usd), "NGN": _d(w.alloc_ngn)}
    return {"USD": _d(w.total_usd), "NGN": _d(w.total_ngn)}


def apply(w, refresh_rate=False, rate_override=None):
    """Works out and stores alloc_usd / alloc_ngn (and the rate used). Call before saving the WCC.
    The rate is the location's by default; rate_override (typed on the WCC) replaces it for this WCC."""
    if not w.value_currency:
        return
    if w.value_currency not in ("USD", "NGN", "BOTH"):
        raise ApiError("The WCC currency must be USD, NGN, or USD and NGN.", 400)
    if w.value_currency == "BOTH":
        w.split_enabled, w.split_percent = False, None
        w.alloc_usd, w.alloc_ngn = _d(w.total_usd).quantize(CENT), _d(w.total_ngn).quantize(CENT)
        return
    other = "NGN" if w.value_currency == "USD" else "USD"
    other_total = _d(w.total_ngn if other == "NGN" else w.total_usd)
    if other_total:
        raise ApiError(f"This WCC has amounts in both USD and NGN on its lines. Pick \"USD and NGN\" "
                       f"as its currency, or take the {other} amounts off the lines.", 400)
    pct = _d(w.split_percent) if w.split_enabled else ZERO
    if pct < 0 or pct > HUNDRED:
        raise ApiError("The split must be between 0% and 100%.", 400)
    override = _d(rate_override)
    if override < 0:
        raise ApiError("The exchange rate must be more than 0.", 400)
    if pct and override:
        w.fx_rate, w.fx_rate_date = override, _today()
    elif pct and (refresh_rate or not w.fx_rate):
        loc = Location.objects.filter(id=w.location_id).first() if w.location_id else None
        if not loc:
            raise ApiError("Pick the WCC's location: its exchange rate is used for the split.", 400)
        if not loc.exchange_rate:
            raise ApiError(f"{loc.name} has no exchange rate. Set it in Settings > Locations first.", 400)
        w.fx_rate, w.fx_rate_date = loc.exchange_rate, loc.exchange_rate_date or _today()
    if not pct:
        w.split_enabled, w.split_percent = False, None
    value = w.total_usd if w.value_currency == "USD" else w.total_ngn
    amounts = split_amounts(value, w.value_currency, pct, w.fx_rate)
    w.alloc_usd, w.alloc_ngn = amounts["USD"], amounts["NGN"]
