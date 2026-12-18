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
                            "invoiceNumber": "UNLSNEPCO260301", "submittedDate": "2026-03-05", "_source": "App",
                            "_currencies": ["USD"]})
    data["PAID"].append({"month": "FEB 2026", "customer": "SNEPCO", "invoicedNgn": 500, "netNgn": 450,
                         "invoiceNumber": "UNLSNEPCO260201", "status": "Paid", "paymentAdvice": "PA123",
                         "paymentDate": "2026-03-01", "_source": "Tracker", "_currencies": ["NGN"]})
    data["SENT_INV"].append({"month": "Mar 2026", "customer": "SNEPCO", "valueNgn": 10, "invoiceNumber": "X1",
                             "_source": "App", "_currencies": ["NGN"]})
    wcc = [{"month": "Mar 2026", "customer": "SNEPCO", "valueNgn": 10, "_source": "App", "_location": "Agbami"},
           {"month": "Mar 2026", "customer": "SNEPCO", "valueUsd": 5, "_source": "App", "_location": "Bonga"}]
    data["OUT_WCC"] = wcc
    data["_wcc_groups"] = s["wcc_groups"](wcc, [])
    sheets = ti.read_workbook(s["excel"](data, "INVOICES"))
    kinds = {name: kind for name, kind, _ in sheets}
    assert kinds == {
        "All Invoices USD": "SENT_INV", "All Invoices NGN": "SENT_INV",
        "Outstanding Invoices USD": "OUT_INV", "Outstanding Invoices NGN": "OUT_INV",
        "Payment Analysis USD": "PAID", "Payment Analysis NGN": "PAID",
    }
    wcc_sheets = ti.read_workbook(s["excel"](data, "WCC"))
    assert {name: kind for name, kind, _ in wcc_sheets} == {
        "Outstanding WCC - Agbami": "OUT_WCC", "Outstanding WCC - Bonga": "OUT_WCC"}
    rows = {name: r for name, _, r in sheets}
    assert len(rows["Outstanding Invoices USD"]) == 1  # the Total line is skipped
    assert rows["Outstanding Invoices NGN"] == []
    out = rows["Outstanding Invoices USD"][0]
    assert out["invoiceNumber"] == "UNLSNEPCO260301" and out["_currency"] == "USD"
    paid = rows["Payment Analysis NGN"][0]
    assert paid["paymentAdvice"] == "PA123" and paid["paymentDate"] == "2026-03-01"
    assert paid["netNgn"] == 450


def test_one_currency_sheet_without_currency_words():
    """A tracker tab named "...USD" whose money headers carry no currency word."""
    import io

    from openpyxl import Workbook

    _, ti = _sched()
    wb = Workbook()
    ws = wb.active
    ws.title = "Outstanding invoices usd"
    ws.append(["S/N", "Month of Service", "Customer Name", "Value of Work Done", "Invoiced Amount Submitted",
               "Invoice Number", "Expected Payment Date"])
    ws.append([1, "Oct-26", "SPDC", 100, 107.5, "UNLREINV261006", "03/12/2026"])
    w = wb.create_sheet("Agbami")  # a per-location WCC tab
    w.append(["S/N", "Month of Service", "Customer Name", "Value of Work Done (Naira)", "Submission Date"])
    w.append([1, "Oct-26", "SPDC", 5000, "01/11/2026"])
    buf = io.BytesIO()
    wb.save(buf)
    sheets = {name: (kind, rows) for name, kind, rows in ti.read_workbook(buf.getvalue())}
    kind, rows = sheets["Outstanding invoices usd"]
    assert kind == "OUT_INV" and rows[0]["invoicedUsd"] == 107.5 and rows[0]["valueUsd"] == 100
    kind, rows = sheets["Agbami"]
    assert kind == "OUT_WCC" and rows[0]["valueNgn"] == 5000


def test_lump_sum_wcc_when_one_location():
    s, _ = _sched()
    rows = [{"_source": "App", "_location": "Agbami"}]
    assert [t for t, _ in s["wcc_groups"](rows, [])] == ["Outstanding WCC"]
