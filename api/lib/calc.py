"""
Calculation engine for location invoices (rig rate and catering) and for
general invoices. Pure functions, no database access.

Ported from the Express app's location-invoice-calc.ts. All maths is done
in Decimal with half-up rounding at the same points as before:
  days / billable days -> 3 dp, money -> 2 dp.

Verified sample (H-PTP, Hilong 16): 12.626 days x 39.12% = 4.939 billable
days; x $30,500/day = $150,639.50; 40% split = $60,255.80; VAT 7.5% =
$4,519.19; total $64,774.99 (see tests/test_calc.py).
"""
from decimal import ROUND_HALF_UP, Decimal

VAT_RATE = Decimal("0.075")  # only a fallback: the rate in use is a setting (api/lib/business.vat_rate)
_3DP = Decimal("0.001")
_2DP = Decimal("0.01")
HUNDRED = Decimal(100)


def D(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def round3(value) -> Decimal:
    return D(value).quantize(_3DP, rounding=ROUND_HALF_UP)


def round2(value) -> Decimal:
    return D(value).quantize(_2DP, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------- location invoices


def calc_rate_line(rate_id, rate_name, daily_rate, company_share_percent, hours_worked=None, billable_days=None):
    """
    Standard: hours -> days (/24, 3dp) -> x share% (3dp) -> x daily rate (2dp).
    Direct entry: billable_days billed as-is (share % recorded, not applied).
    """
    daily_rate = D(daily_rate)
    share = D(company_share_percent)
    if billable_days is not None:
        billable = round3(billable_days)
        return {
            "rateId": rate_id,
            "rateName": rate_name,
            "dailyRate": daily_rate,
            "hoursWorked": Decimal(0),
            "days": billable,
            "companySharePercent": share,
            "billableDays": billable,
            "amount": round2(billable * daily_rate),
        }
    hours = D(hours_worked or 0)
    days = round3(hours / 24)
    billable = round3(days * (share / HUNDRED))
    return {
        "rateId": rate_id,
        "rateName": rate_name,
        "dailyRate": daily_rate,
        "hoursWorked": hours,
        "days": days,
        "companySharePercent": share,
        "billableDays": billable,
        "amount": round2(billable * daily_rate),
    }


def calc_catering_line(category, unit_price, quantity):
    unit_price = D(unit_price)
    return {
        "category": category,
        "unitPrice": unit_price,
        "quantity": int(quantity),
        "amount": round2(D(quantity) * unit_price),
    }


def sum_amounts(amounts) -> Decimal:
    return round2(sum((D(a) for a in amounts), Decimal(0)))


def calc_splits(sub_total, splits, vat_rate=None):
    """
    splits: [{"bankAccountId": int, "percent": number}] summing to 100.
    Each share is rounded to 2dp; any rounding remainder goes to the last
    share so the shares add back up to sub_total exactly.
    """
    if not splits:
        return []
    sub_total = D(sub_total)
    amounts = [round2(sub_total * (D(s["percent"]) / HUNDRED)) for s in splits]
    remainder = round2(sub_total - round2(sum(amounts, Decimal(0))))
    if remainder != 0:
        amounts[-1] = round2(amounts[-1] + remainder)
    out = []
    for s, amount in zip(splits, amounts, strict=False):
        vat = round2(amount * (VAT_RATE if vat_rate is None else D(vat_rate)))
        out.append(
            {
                "bankAccountId": s["bankAccountId"],
                "percent": D(s["percent"]),
                "splitAmount": amount,
                "vat": vat,
                "total": round2(amount + vat),
            }
        )
    return out


# ---------------------------------------------------------------- general invoices


def calc_invoice_totals(line_items, markup_percent, apply_vat_on_subtotal, markup_amount=None, vat_rate=None):
    """
    Same rules as invoices.ts calcTotals():
      subTotalA = sum(qty x rate)
      serviceCharge = subTotalA x markup% (2dp), or the fixed markup amount when one is given
      subTotalB = subTotalA + serviceCharge
      VAT = 7.5% of serviceCharge when there is a markup;
            7.5% of subTotalA when markup is 0 and applyVatOnSubtotal;
            otherwise 0.
    """
    sub_a = sum((D(i["qty"]) * D(i["rate"]) for i in line_items), Decimal(0))
    if markup_amount is not None and D(markup_amount) > 0:  # a set value, not a percentage
        service = round2(D(markup_amount))
        markup = effective_markup_percent(service, sub_a)
    else:
        markup = D(markup_percent)
        service = round2(sub_a * (markup / HUNDRED))
    sub_b = sub_a + service
    rate = VAT_RATE if vat_rate is None else D(vat_rate)
    if markup > 0:
        vat = round2(service * rate)
    elif markup == 0 and apply_vat_on_subtotal:
        vat = round2(sub_a * rate)
    else:
        vat = Decimal(0)
    return {"subTotalA": sub_a, "serviceCharge": service, "subTotalB": sub_b, "vat": vat, "total": sub_b + vat,
            "markupPercent": markup}


def effective_markup_percent(service, sub_a):
    """The percentage a fixed markup works out to (kept in markup_percent, max 999.99; at least 0.01)."""
    if sub_a <= 0:
        return Decimal("0.01")
    pct = (D(service) / D(sub_a) * HUNDRED).quantize(Decimal("0.01"))
    return min(max(pct, Decimal("0.01")), Decimal("999.99"))


def to_json_numbers(obj):
    """Decimals -> floats, recursively (for API responses)."""
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, dict):
        return {k: to_json_numbers(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_json_numbers(v) for v in obj]
    return obj
