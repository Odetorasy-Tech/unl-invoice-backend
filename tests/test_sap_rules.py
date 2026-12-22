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


def test_line_amounts():
    from decimal import ROUND_HALF_UP, Decimal

    ns = _load()
    ns["round2"] = lambda v: Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    amounts = ns["invoice_line_amounts"]
    inv = types.SimpleNamespace
    plain = inv(is_split=False, split_percent=None, split_amount=None,
                sub_total_a=Decimal("1000"), service_charge=Decimal("100"), sub_total_b=Decimal("1100"))
    assert amounts(plain, "with_markup") == [Decimal("1000.00"), Decimal("100.00")]
    assert amounts(plain, "service") == [Decimal("1100.00")]
    # 40% split: lines add up to the split amount exactly
    split = inv(is_split=True, split_percent=Decimal("40"), split_amount=Decimal("440.01"),
                sub_total_a=Decimal("1000.03"), service_charge=Decimal("100"), sub_total_b=Decimal("1100.03"))
    lines = amounts(split, "with_markup")
    assert lines[0] == Decimal("400.01") and sum(lines) == Decimal("440.01")


def test_bulk_posting_date():
    from datetime import datetime, timezone

    ns = _load()
    bulk = ns["bulk_posting_date"]
    inv = types.SimpleNamespace
    # November invoice made in December -> 30 November
    made_dec = datetime(2026, 12, 3, 10, tzinfo=timezone.utc)
    assert bulk(inv(period="NOVEMBER 2026", created_at=made_dec, invoice_date="2026-12-03")) == date(2026, 11, 30)
    # made in its own period month -> the day it was made
    made_nov = datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    assert bulk(inv(period="Nov 2026", created_at=made_nov, invoice_date="2026-11-20")) == date(2026, 11, 20)
    # February month-end
    assert bulk(inv(period="FEBRUARY 2026", created_at=made_dec, invoice_date="2026-03-01")) == date(2026, 2, 28)


def test_location_amount_shared_over_line_products():
    """Products picked per location line: the invoice's part is shared by line amounts and adds up exactly."""
    from decimal import Decimal as D

    ns = _load()
    ns["round2"] = lambda v: D(v).quantize(D("0.01"))
    share = ns["_share"]
    out = share([("6001", D("300")), ("6002", D("700"))], D("1000.01"))
    assert out == [("6001", D("300.00")), ("6002", D("700.01"))]
    assert share([("6001", D("5"))], D("99.999")) == [("6001", D("100.00"))]


def test_rejected_invoices_are_not_posted():
    ns = _load()
    rej = ns["is_rejected"]
    doc = types.SimpleNamespace
    assert not rej(doc(rejected_date=None, resubmitted_date=None))
    assert rej(doc(rejected_date="2026-12-10", resubmitted_date=None))
    assert rej(doc(rejected_date="2026-12-10", resubmitted_date="2026-12-01"))
    assert not rej(doc(rejected_date="2026-12-10", resubmitted_date="2026-12-12"))
    problems = ["x"]
    ns["_rejected_problem"](doc(rejected_date="2026-12-10", resubmitted_date=None), problems)
    assert problems[0].startswith("Rejected by the client on 2026-12-10")
