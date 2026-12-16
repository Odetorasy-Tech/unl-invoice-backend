"""Pure calculation tests - run with: python -m pytest tests/test_calc.py"""
from decimal import Decimal

from api.lib.calc import calc_catering_line, calc_invoice_totals, calc_rate_line, calc_splits, sum_amounts


def test_verified_sample_invoice():
    # 12.626 days = 303.024 hours
    line = calc_rate_line(1, "Operating rate", 30500, Decimal("39.12"), hours_worked=303.024)
    assert line["days"] == Decimal("12.626")
    assert line["billableDays"] == Decimal("4.939")
    assert line["amount"] == Decimal("150639.50")

    splits = calc_splits(line["amount"], [{"bankAccountId": 1, "percent": 40}, {"bankAccountId": 2, "percent": 60}])
    assert splits[0]["splitAmount"] == Decimal("60255.80")
    assert splits[0]["vat"] == Decimal("4519.19")
    assert splits[0]["total"] == Decimal("64774.99")
    assert splits[0]["splitAmount"] + splits[1]["splitAmount"] == Decimal("150639.50")


def test_direct_billable_days_skip_share():
    line = calc_rate_line(1, "Standby", 1000, 50, billable_days=2.5)
    assert line["billableDays"] == Decimal("2.500")
    assert line["hoursWorked"] == 0
    assert line["amount"] == Decimal("2500.00")


def test_three_way_split_remainder_goes_to_last():
    splits = calc_splits(Decimal("100.00"), [{"bankAccountId": i, "percent": p} for i, p in [(1, 33), (2, 33), (3, 34)]])
    assert [s["splitAmount"] for s in splits] == [Decimal("33.00"), Decimal("33.00"), Decimal("34.00")]
    splits = calc_splits(Decimal("10.01"), [{"bankAccountId": i, "percent": Decimal("33.33")} for i in range(2)] + [
        {"bankAccountId": 9, "percent": Decimal("33.34")}
    ])
    assert sum(s["splitAmount"] for s in splits) == Decimal("10.01")


def test_catering_and_sum():
    line = calc_catering_line("EXTRA_BREAKFAST", "12.5", 3)
    assert line["amount"] == Decimal("37.50")
    assert sum_amounts([Decimal("0.1"), Decimal("0.2")]) == Decimal("0.30")


def test_general_invoice_totals():
    items = [{"qty": 2, "rate": 1000}, {"qty": 1, "rate": 500}]
    t = calc_invoice_totals(items, 10, False)
    assert t["subTotalA"] == 2500
    assert t["serviceCharge"] == Decimal("250.00")
    assert t["vat"] == Decimal("18.75")
    assert t["total"] == Decimal("2768.75")

    t0 = calc_invoice_totals(items, 0, True)
    assert t0["vat"] == Decimal("187.50")
    assert calc_invoice_totals(items, 0, False)["vat"] == 0
