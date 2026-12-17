"""Deductions and the SETTLE spread (no database)."""
import pathlib
import re
from decimal import Decimal

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "receipts.py").read_text()


def _load():
    code = re.sub(r"^from api\.models import \([^)]*\)\n", "", SRC, flags=re.M | re.S)
    code = re.sub(r"^from (django|api)[^\n]*\n", "", code, flags=re.M)
    ns = {"__name__": "rc", "ApiError": Exception, "Sum": None, "transaction": None, "timezone": None,
          "_description": None, "invoice_amount_due": None}
    for name in ("Client", "ClientPaymentSettings", "DebitNote", "DebitNotePayment", "Invoice", "InvoicePayment",
                 "LocationInvoice", "LocationInvoicePayment", "Receipt"):
        ns[name] = type(name, (), {})
    exec(compile(code, "receipts.py", "exec"), ns)
    return ns


def test_deductions_on_markup():
    rc = _load()
    item = {"outstanding": 1182.5, "vat": 82.5, "base": 100.0, "markupPart": 100.0, "reimPart": 1000.0}
    vat, wht, ncd, net = rc["deductions"](item, True, 5, 1, "MARKUP")
    assert (vat, wht, ncd) == (Decimal("82.50"), Decimal("5.00"), Decimal("1.00"))
    assert net == Decimal("1094.00")
    vat, wht, ncd, net = rc["deductions"](item, False, 2, 0, "MARKUP")
    assert (vat, wht, ncd, net) == (0, Decimal("2.00"), 0, Decimal("1180.50"))
    assert rc["deductions"](item, False, 5, 0, "REIM")[1] == Decimal("50.00")
    assert rc["deductions"](item, False, 5, 0, "BOTH")[1] == Decimal("55.00")
    note = dict(item, noDeductions=True)
    assert rc["deductions"](note, True, 5, 1, "BOTH") == (0, 0, 0, Decimal("1182.50"))
