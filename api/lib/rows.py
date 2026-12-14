"""
Model instance -> dict with the same camelCase keys Drizzle produced
(Drizzle used the TS property names, e.g. client_id -> clientId).
"""
from datetime import datetime
from decimal import Decimal

from .serial import iso

KEY_OVERRIDES = {
    "ngn_daily_rate": "ngndailyRate",
    "usd_daily_rate": "usddailyRate",
}


def camel(name: str) -> str:
    if name in KEY_OVERRIDES:
        return KEY_OVERRIDES[name]
    head, *rest = name.split("_")
    return head + "".join(p[:1].upper() + p[1:] for p in rest)


def row(instance, decimals="number", exclude=()):
    """
    decimals="number": Decimal -> float (what most Express routes sent)
    decimals="string": Decimal -> str  (raw Drizzle rows, e.g. WCC routes)
    """
    out = {}
    for field in instance._meta.concrete_fields:
        if field.name in exclude or field.attname in exclude:
            continue
        value = getattr(instance, field.attname)
        if isinstance(value, Decimal):
            value = float(value) if decimals == "number" else str(value)
        elif isinstance(value, datetime):
            value = iso(value)
        out[camel(field.attname)] = value
    return out
