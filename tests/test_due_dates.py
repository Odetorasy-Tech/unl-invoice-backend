"""Due date = (resubmitted, else sent, else invoice date) + (invoice's own terms, else client's)."""
import types

from api.lib import due_dates as dd

N = types.SimpleNamespace


def test_due_date_rule():
    client = N(payment_terms_days=30)
    inv = N(invoice_date="2026-12-01", sent_date=None, resubmitted_date=None, payment_terms_days=None)
    assert dd.due_date(inv, client) == "2026-12-31"  # invoice date + client terms
    inv.sent_date = "2026-12-05"
    assert dd.due_date(inv, client) == "2027-01-04"  # sent date wins
    inv.payment_terms_days = 0
    assert dd.due_date(inv, client) == "2026-12-05"  # the invoice's own terms win, even 0
    inv.resubmitted_date = "2026-12-20"
    assert dd.due_date(inv, client) == "2026-12-20"
    assert dd.due_date(N(invoice_date="bad", sent_date=None, resubmitted_date=None, payment_terms_days=None), client) is None
    assert dd.terms_for(N(payment_terms_days=None), None) == 15
