"""The reconciliation rules of the WCC / PFI / SE spec, without a database."""
import pathlib
import re
from decimal import Decimal as D

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "reconcile.py").read_text()


def _load():
    # drop the imports (multi-line "from api.models import (...)" too)
    code = re.sub(r"^from (django|api)[^\n(]*\([^)]*\)\n", "", SRC, flags=re.M)
    code = re.sub(r"^from (django|api)[^\n]*\n", "", code, flags=re.M)
    ns = {"__name__": "rc", "ApiError": Exception, "transaction": None, "timezone": None, "se_lib": None,
          "wcc_currency": None, **{m: None for m in ("Invoice", "Location", "SeChange", "SeCoverage", "ServiceEntry", "Wcc", "WccExcessApplication")}}
    exec(compile(code, "reconcile.py", "exec"), ns)
    return ns


rc = _load()
USD = lambda v: {"USD": D(v), "NGN": D(0)}  # noqa: E731


def _run(value, ses, rate=None):
    return rc["allocate"](USD(value), [(i, USD(v)) for i, v in enumerate(ses, start=1)], rate)


def _status(value, ses, received=0):
    a = _run(value, ses)
    excess = {c: sum((p["excess"][c] for p in a["perSe"].values()), D(0)) for c in ("USD", "NGN")}
    return rc["status_of"](USD(value), any(ses), a["covered"], USD(received), a["left"], excess), a


def test_scenario_1_one_se_equal():
    st, a = _status(1000, [1000])
    assert st == "FULLY_COVERED" and a["perSe"][1]["excess"]["USD"] == 0


def test_scenario_2_several_ses_equal():
    st, a = _status(1000, [400, 350, 250])
    assert st == "FULLY_COVERED"
    assert [a["perSe"][i]["allocated"]["USD"] for i in (1, 2, 3)] == [D(400), D(350), D(250)]


def test_scenario_3_one_se_above():
    st, a = _status(1000, [1500])
    assert st == "EXCESS"
    assert a["perSe"][1]["allocated"]["USD"] == D(1000) and a["perSe"][1]["excess"]["USD"] == D(500)


def test_scenario_4_several_ses_above_latest_carries_excess():
    st, a = _status(1000, [700, 600])
    assert st == "EXCESS"
    assert a["perSe"][1]["excess"]["USD"] == 0
    assert (a["perSe"][2]["allocated"]["USD"], a["perSe"][2]["excess"]["USD"]) == (D(300), D(300))


def test_additional_se_after_fully_covered_is_all_excess():
    st, a = _status(1000, [1000, 500])
    assert st == "EXCESS" and a["perSe"][2]["excess"]["USD"] == D(500) and a["perSe"][2]["allocated"]["USD"] == 0


def test_partial_raised_and_rounding():
    assert _status(1000, [400])[0] == "PARTIAL_SE"
    assert _status(1000, [])[0] == "RAISED_SENT"
    assert _status(1000, [999.40])[0] == "FULLY_COVERED"  # within 1
    assert _status(1000, [1000.80])[0] == "FULLY_COVERED"
    assert _status(300, [], received=300)[0] == "COVERED_BY_EXCESS"
    assert _status(1000, [400], received=600)[0] == "FULLY_COVERED"


def test_dual_currency_one_fills_the_other_at_the_rate():
    a = rc["allocate"]({"USD": D(100), "NGN": D(150000)}, [(1, {"USD": D(200), "NGN": D(0)})], D(1500))
    assert a["left"] == {"USD": D(0), "NGN": D(0)}
    assert a["perSe"][1]["excess"]["USD"] == D(0)


def test_convert():
    assert rc["convert"](200, "USD", "NGN", D("1500")) == D("300000.00")
    assert rc["convert"](300000, "NGN", "USD", D("1500")) == D("200.00")
