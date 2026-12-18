"""WCC balance and SE excess math (no database: the module is loaded with fake models)."""
import pathlib
import re
import types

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
