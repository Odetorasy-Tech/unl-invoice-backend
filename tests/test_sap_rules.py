"""SAP rules (automatic posting date, invoice shape) without Django or a database."""
import pathlib
import re
import types
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load():
    src = (ROOT / "api/sap/service.py").read_text()
    # drop project/Django imports; the two functions under test don't use them
    src = re.sub(r"^from (django|api)[^\n]*\((?:[^)]*)\)\n", "", src, flags=re.M)
    src = re.sub(r"^from (django|api|\.)[^\n]*\n", "", src, flags=re.M)
    ns = {"__name__": "service_under_test"}
    stub = type("Stub", (), {})
    for n in ("Client", "Invoice", "LocationInvoice", "SapClientConfig", "SapSettings", "SapUploadBatch",
              "SapUploadItem", "SalesOrder", "SoItem"):
        ns[n] = stub
    exec(compile(src, "service.py", "exec"), ns)
    return ns


def test_rules():
    ns = _load()
    auto = ns["auto_posting_date"]
    assert auto("2026-11-05", today=date(2026, 12, 3)) == date(2026, 11, 30)
    assert auto("2026-12-02", today=date(2026, 12, 15)) == date(2026, 12, 2)
    assert auto("2026-02-10", today=date(2026, 3, 1)) == date(2026, 2, 28)
    shape = ns["invoice_shape"]
    inv = types.SimpleNamespace
    assert shape(inv(markup_percent=10, line_items=[{"description": "REIMBURSEMENT FOR X"}], description=None)) == "with_markup"
    assert shape(inv(markup_percent=0, line_items=[{"description": "Markup on Reimbursement for X"}], description=None)) == "markup_only"
    assert shape(inv(markup_percent=0, line_items=[{"description": "Reimbursement for Forklift"}], description=None)) == "reimbursement"
    assert shape(inv(markup_percent=0, line_items=[{"description": "MONTHLY OFFICE & YARD CHARGE BACK"}], description=None)) == "service"
