"""
Invoice numbers are shared by normal invoices (and pro formas) and location invoices: the number
is the SAP external reference, the tracker key and the payment-matching key, so it must be unique
across both tables. A location invoice may hold several numbers in one field ("A01,A02").
"""
import re

from django.db import connection

from .errors import ApiError


def _parts(value) -> list[str]:
    return [p.strip() for p in str(value or "").split(",") if p.strip()]


def taken(numbers, exclude_invoice_id=None, exclude_location_id=None) -> set[str]:
    """Which of these numbers are already used by another document."""
    from api.models import Invoice, LocationInvoice

    wanted = {n for v in numbers for n in _parts(v)}
    if not wanted:
        return set()
    used = set()
    inv = Invoice.all_objects.filter(invoice_number__in=wanted)
    if exclude_invoice_id:
        inv = inv.exclude(id=exclude_invoice_id)
    used |= set(inv.values_list("invoice_number", flat=True))
    loc = LocationInvoice.objects.all()
    if exclude_location_id:
        loc = loc.exclude(id=exclude_location_id)
    for n in wanted:  # location numbers can be lists: match whole parts only
        rows = loc.filter(invoice_number__contains=n).values_list("invoice_number", flat=True)
        if any(n in _parts(r) for r in rows):
            used.add(n)
    return used & wanted


def guard(numbers, exclude_invoice_id=None, exclude_location_id=None):
    """
    Call inside the transaction that saves the numbers. Locks each number for the rest of the
    transaction (two people saving the same number at once: the second waits, then is refused).
    """
    parts = sorted({n for v in numbers for n in _parts(v)})
    if connection.vendor == "postgresql":
        with connection.cursor() as cur:
            for n in parts:
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"invoice-number:{n}"])
    used = taken(parts, exclude_invoice_id, exclude_location_id)
    if used:
        raise ApiError(f"Invoice number {', '.join(sorted(used))} is already used. Pick the next free number.", 400)


def next_numbers(prefix: str, count: int = 1) -> list[str]:
    """The next `count` free numbers for a prefix, e.g. UNLBORRINV2612 -> UNLBORRINV261207."""
    from api.models import Invoice, LocationInvoice

    prefix = prefix.strip()
    if not prefix:
        raise ApiError("prefix is required", 400)
    pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    best = 0
    existing = list(Invoice.all_objects.filter(invoice_number__startswith=prefix).values_list("invoice_number", flat=True))
    existing += [p for v in LocationInvoice.objects.filter(invoice_number__contains=prefix)
                 .values_list("invoice_number", flat=True) for p in _parts(v)]
    for n in existing:
        m = pattern.match(n)
        if m:
            best = max(best, int(m.group(1)))
    return [f"{prefix}{seq:02d}" for seq in range(best + 1, best + 1 + max(1, min(count, 50)))]
