"""The Excel hero band splits a report title into lead words, a serif accent word and a subtitle."""
import ast
from pathlib import Path

SRC = (Path(__file__).resolve().parents[1] / "api" / "lib" / "xlsx_report.py").read_text()


def _split_title(title):
    fn = next(n for n in ast.parse(SRC).body if isinstance(n, ast.FunctionDef) and n.name == "_split_title")
    ns = {}
    exec(compile(ast.Module([fn], []), "xlsx_report", "exec"), ns)
    return ns["_split_title"](title)


def test_dash_gives_subtitle():
    assert _split_title("Statement of overdue invoices - Acme") == ("Statement of overdue", "invoices", "Acme")


def test_comma_keeps_date_range_together():
    assert _split_title("Weekly invoice report, 21 Dec - 27 Dec 2026") == ("Weekly invoice", "report", "21 Dec - 27 Dec 2026")


def test_no_accent_on_codes():
    assert _split_title("Payment PMT-2026-0002") == ("Payment PMT-2026-0002", "", "")
