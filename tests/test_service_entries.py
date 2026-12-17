"""WCC balance and SE excess math (no database: the module is loaded with fake models)."""
import pathlib
import re
import types
from decimal import Decimal

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "service_entries.py").read_text()


class _Apps:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, **kw):
        key, value = next(iter(kw.items()))
        return [r for r in self.rows if getattr(r, key) == value]


def _load(apps):
    code = re.sub(r"^from api\.models import \([^)]*\)\n", "", SRC, flags=re.M | re.S)
    code = re.sub(r"^from (django|api)[^\n]*\n", "", code, flags=re.M)
    ns = {"__name__": "se", **{n: object for n in ("Invoice", "LocationInvoice", "ServiceEntry", "Wcc", "WccLineItem")}}
    exec(compile(code, "service_entries.py", "exec"), ns)
    ns["WccExcessApplication"] = types.SimpleNamespace(objects=_Apps(apps))
    return ns


def test_norm():
    ns = _load([])
    assert ns["norm"]("  se1234 ") == "SE1234"
    assert ns["norm"](None) == ""


def test_balance_with_excess_and_knock_off():
    app = types.SimpleNamespace(from_wcc_id=1, to_wcc_id=2, currency="USD", amount=Decimal("30"))
    ns = _load([app])
    ns["invoices_by_se"] = lambda numbers: {}
    w1 = types.SimpleNamespace(id=1, total_usd=Decimal("100"), total_ngn=None)
    ses = [types.SimpleNamespace(se_number="A", amount_usd=Decimal("80"), amount_ngn=None),
           types.SimpleNamespace(se_number="B", amount_usd=Decimal("70"), amount_ngn=Decimal("5"))]
    s = ns["wcc_summary"](w1, ses)
    assert s["USD"] == {"wcc": 100.0, "se": 150.0, "coveredIn": 0.0, "remaining": 0.0,
                        "excess": 50.0, "appliedOut": 30.0, "available": 20.0}
    assert s["NGN"]["excess"] == 5.0
    # the other WCC: 30 of its 100 covered by WCC 1's excess
    w2 = types.SimpleNamespace(id=2, total_usd=Decimal("100"), total_ngn=Decimal("0"))
    s2 = ns["wcc_summary"](w2, [types.SimpleNamespace(se_number="C", amount_usd=Decimal("50"), amount_ngn=None)])
    assert s2["USD"]["remaining"] == 20.0 and s2["USD"]["coveredIn"] == 30.0


def test_two_currency_wcc_covered_per_currency():
    ns = _load([])
    invs = [{"currency": "NGN", "beforeVat": 42457959.49}, {"currency": "USD", "beforeVat": 43318.80}]
    ns["invoices_by_se"] = lambda numbers: {"SE9": invs}
    w = types.SimpleNamespace(id=9, total_usd=Decimal("43318.80"), total_ngn=Decimal("42457959.49"))
    # SE with no amount: both invoices count
    s = ns["wcc_summary"](w, [types.SimpleNamespace(se_number="SE9", amount_usd=None, amount_ngn=None)])
    assert s["NGN"]["remaining"] == 0.0 and s["USD"]["remaining"] == 0.0
    # SE with only a USD amount typed: USD from the SE, NGN from its NGN invoice
    s = ns["wcc_summary"](w, [types.SimpleNamespace(se_number="SE9", amount_usd=Decimal("40000"), amount_ngn=None)])
    assert s["USD"]["remaining"] == 3318.8 and s["NGN"]["remaining"] == 0.0
