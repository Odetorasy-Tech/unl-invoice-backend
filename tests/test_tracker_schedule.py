"""The schedule workbook (no database): every sheet is recognised again when uploaded."""
import pathlib
import re
import types
from datetime import date

from tests.test_tracker_import import _load

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "tracker_schedule.py").read_text()


def _sched():
    ti = types.SimpleNamespace(**{k: v for k, v in _load().items() if not k.startswith("__")})
    code = re.sub(r"^from api\.models import \([^)]*\)\n", "", SRC, flags=re.M | re.S)
    code = re.sub(r"^from (django|api)[^\n]*\n", "", code, flags=re.M)
    ns = {"__name__": "sched", "ti": ti, "se_lib": None, "reconcile": None, "_description": None, "invoice_amount_due": None,
          "today": date.today}
    exec(compile(code, "tracker_schedule.py", "exec"), ns)
    return ns, ti


def test_schedule_round_trip():
    s, ti = _sched()
    data = {k: [] for _, k, _ in s["SHEETS"]}
    data["OUT_INV"].append({"month": "MARCH 2026", "customer": "SNEPCO", "invoicedUsd": 1000,
                            "invoiceNumber": "UNLSNEPCO260301", "submittedDate": "2026-03-05", "_source": "App"})
    data["PAID"].append({"month": "FEB 2026", "customer": "SNEPCO", "invoicedNgn": 500, "netNgn": 450,
                         "invoiceNumber": "UNLSNEPCO260201", "status": "Paid", "paymentAdvice": "PA123",
                         "paymentDate": "2026-03-01", "_source": "Tracker"})
    data["SENT_WCC"].append({"month": "Mar 2026", "customer": "SNEPCO", "valueUsd": 10, "_source": "App"})
    data["OUT_WCC"].append({"month": "Mar 2026", "customer": "SNEPCO", "valueNgn": 10, "_source": "App"})
    data["SENT_INV"].append({"month": "Mar 2026", "customer": "SNEPCO", "valueNgn": 10, "_source": "App"})
    sheets = ti.read_workbook(s["excel"](data))
    kinds = {name: kind for name, kind, _ in sheets}
    assert kinds == {"Sent WCC": "SENT_WCC", "Outstanding WCC": "OUT_WCC", "Sent Invoices": "SENT_INV",
                     "Outstanding Invoices": "OUT_INV", "Payment Analysis": "PAID"}
    rows = {kind: r for _, kind, r in sheets}
    assert len(rows["OUT_INV"]) == 1  # the Total line is skipped
    assert rows["OUT_INV"][0]["invoiceNumber"] == "UNLSNEPCO260301"
    paid = rows["PAID"][0]
    assert paid["paymentAdvice"] == "PA123" and paid["paymentDate"] == "2026-03-01"
