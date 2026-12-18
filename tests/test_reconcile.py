"""Reconciliation rules that need no database: currency conversion and WCC status."""
import pathlib
import re
import types
from decimal import Decimal

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "reconcile.py").read_text()


def _load():
    code = re.sub(r"^from (django|api)[^\n]*\n", "", SRC, flags=re.M)
    ns = {"__name__": "rc", "ApiError": Exception, "transaction": None, "timezone": None,
          "se_lib": None, "wcc_currency": None, "Location": None, "SeCoverage": None,
          "ServiceEntry": None, "Wcc": None, "WccExcessApplication": None}
    exec(compile(code, "reconcile.py", "exec"), ns)
    return ns


def _bal(**kw):
    base = {"needed": Decimal(0), "covered": Decimal(0), "direct": Decimal(0), "excess": Decimal(0),
            "legacy": Decimal(0), "outstanding": Decimal(0)}
    return {c: {**base, **kw.get(c, {})} for c in ("USD", "NGN")}


def test_convert():
    rc = _load()
    assert rc["convert"](200, "USD", "NGN", Decimal("1500")) == Decimal("300000.00")
    assert rc["convert"](300000, "NGN", "USD", Decimal("1500")) == Decimal("200.00")
    assert rc["convert"](10, "USD", "USD", None) == Decimal("10.00")


def test_status():
    rc = _load()
    w = types.SimpleNamespace(id=1)
    st = rc["status"]
    assert st(w, _bal(), False) == "NO_SE"
    assert st(w, _bal(USD={"needed": 100, "outstanding": 100}), True) == "SE_UNRECONCILED"
    assert st(w, _bal(USD={"needed": 100, "covered": 40, "direct": 40, "outstanding": 60}), True) == "PARTLY_COVERED"
    assert st(w, _bal(USD={"needed": 100, "covered": 100, "direct": 100}), True) == "COVERED"
    # covered only by another SE's excess: paid on arrival, no invoice
    assert st(w, _bal(USD={"needed": 100, "covered": 100, "excess": 100}), False) == "COVERED_BY_EXCESS"
