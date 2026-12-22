"""Trade receivables summary (no database)."""
import pathlib
import re

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "reports" / "distribution.py").read_text()


def _load():
    code = re.sub(r"^from (api)[^\n(]*\([^)]*\)\n", "", SRC, flags=re.M)
    code = re.sub(r"^from api[^\n]*\n", "", code, flags=re.M)
    ns = {"__name__": "dist"}
    exec(compile(code, "distribution.py", "exec"), ns)
    return ns


def test_summary_by_client_and_band():
    ns = _load()
    rows = [
        {"clientCode": "A", "clientName": "Alpha", "currency": "USD", "ageBand": "Not due", "outstanding": 100.0},
        {"clientCode": "A", "clientName": "Alpha", "currency": "USD", "ageBand": "31-60 days", "outstanding": 50.0},
        {"clientCode": "B", "clientName": "Beta", "currency": "USD", "ageBand": "Over 90 days", "outstanding": 10.0},
        {"clientCode": "B", "clientName": "Beta", "currency": "NGN", "ageBand": "Not due", "outstanding": 5000.0},
    ]
    out = ns["receivable_summary"](rows)
    alpha = next(r for r in out if r.get("clientCode") == "A")
    assert alpha["total"] == 150.0 and alpha["31-60 days"] == 50.0
    usd_total = next(r for r in out if r.get("clientName") == "TOTAL USD")
    assert usd_total["total"] == 160.0 and usd_total["Over 90 days"] == 10.0
    assert next(r for r in out if r.get("clientName") == "TOTAL NGN")["total"] == 5000.0
