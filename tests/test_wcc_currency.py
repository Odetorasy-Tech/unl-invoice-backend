"""WCC currency split maths (no database)."""
import pathlib
import re
from decimal import Decimal

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "wcc_currency.py").read_text()


def _load():
    code = re.sub(r"^from api[^\n]*\n", "", SRC, flags=re.M)
    ns = {"__name__": "wc", "ApiError": Exception, "Location": None}
    exec(compile(code, "wcc_currency.py", "exec"), ns)
    return ns


def test_split_both_ways():
    ns = _load()
    s = ns["split_amounts"]
    # the spec's example: $1,000, 20% to NGN at 1,500
    assert s(1000, "USD", 20, 1500) == {"USD": Decimal("800.00"), "NGN": Decimal("300000.00")}
    # a naira WCC with 20% paid in dollars
    assert s(1500000, "NGN", 20, 1500) == {"NGN": Decimal("1200000.00"), "USD": Decimal("200.00")}
    # no split
    assert s(1000, "USD", 0, None) == {"USD": Decimal("1000.00"), "NGN": Decimal("0.00")}


def test_dual_currency_wcc():
    import types
    from decimal import Decimal as D

    apply = _load()["apply"]
    w = types.SimpleNamespace(value_currency="BOTH", split_enabled=True, split_percent=D(20), total_usd=D("1000"),
                              total_ngn=D("500000"), fx_rate=None, location_id=None)
    apply(w)
    assert (w.alloc_usd, w.alloc_ngn, w.split_enabled) == (D("1000.00"), D("500000.00"), False)
    w2 = types.SimpleNamespace(value_currency="USD", split_enabled=False, split_percent=None, total_usd=D("1000"),
                               total_ngn=D("5"), fx_rate=None, location_id=None)
    try:
        apply(w2)
        raise AssertionError("single currency with amounts in both must be refused")
    except Exception as exc:  # noqa: BLE001
        assert "both USD and NGN" in str(exc)
