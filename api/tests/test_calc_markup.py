"""Markup as a percentage or as a set value."""
import pathlib
from decimal import Decimal

ns = {}
exec(compile((pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "calc.py").read_text(), "calc.py", "exec"), ns)
calc = ns["calc_invoice_totals"]


def test_percentage_markup():
    t = calc([{"qty": 2, "rate": 500}], Decimal("10"), False)
    assert t["serviceCharge"] == Decimal("100.00") and t["vat"] == Decimal("7.50") and t["markupPercent"] == Decimal("10")


def test_set_value_markup():
    t = calc([{"qty": 1, "rate": 1000}], Decimal("0"), False, Decimal("250"))
    assert t["serviceCharge"] == Decimal("250.00")
    assert t["vat"] == Decimal("18.75")  # VAT on the markup, as with a percentage
    assert t["total"] == Decimal("1268.75")
    assert t["markupPercent"] == Decimal("25.00")
