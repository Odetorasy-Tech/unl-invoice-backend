"""Small helpers so JSON output matches what the Express API returned."""
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal


def iso(dt):
    """JS Date.toISOString(): UTC, milliseconds, 'Z'. Naive values are UTC."""
    if dt is None:
        return None
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
    return str(dt)


def num(value):
    """Decimal/str -> float for JSON (Express sent numbers). None stays None."""
    if value is None:
        return None
    return float(value)


def num0(value):
    """Like num() but None -> 0 (Express used Number(null) === 0 in places)."""
    return 0.0 if value is None else float(value)


def dec(value):
    """Anything numeric -> Decimal, via str to avoid float artefacts."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def money(value, places="0.01"):
    return dec(value).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def dstr(value):
    """Decimal -> the string Postgres/Drizzle returned (used for WCC rows)."""
    return None if value is None else str(value)
