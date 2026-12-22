"""
Due date of an invoice or location invoice:

    due date = start date + payment terms (days)

  start date     the resubmitted date (after a rejection), else the date it was sent to the client,
                 else the invoice date
  payment terms  the invoice's own payment terms if it has them, else the client's default
"""
from datetime import date, timedelta

DEFAULT_TERMS = 15


def terms_for(doc, client) -> int:
    own = getattr(doc, "payment_terms_days", None)
    if own is not None:
        return int(own)
    if client is not None and getattr(client, "payment_terms_days", None) is not None:
        return int(client.payment_terms_days)
    return DEFAULT_TERMS


def _iso(v):
    s = str(v or "").strip()[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def start_date(doc):
    return _iso(getattr(doc, "resubmitted_date", None)) or _iso(getattr(doc, "sent_date", None)) \
        or _iso(getattr(doc, "invoice_date", None))


def due_date(doc, client) -> str | None:
    start = start_date(doc)
    return (start + timedelta(days=terms_for(doc, client))).isoformat() if start else None


def refresh(doc, client) -> None:
    """Sets doc.due_date from the rule above (does not save)."""
    doc.due_date = due_date(doc, client)
