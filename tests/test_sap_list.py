"""SAP's sales order list export: cells have no addresses, so it is read from the XML."""
import importlib.util
import io
import zipfile
from pathlib import Path

spec = importlib.util.spec_from_file_location("upload_file", Path(__file__).parents[1] / "api/sap/upload_file.py")
upload_file = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upload_file)


def _cell(text):
    return f'<c t="inlineStr"><is><t>{text}</t></is></c>'


def _xlsx(rows):
    body = "".join("<row>" + "".join(_cell(v) for v in r) + "</row>" for r in rows)
    sheet = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        + body
        + "</sheetData></worksheet>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def test_reads_list():
    data = _xlsx([
        ["Sales Orders (All Orders)"],
        ["Status", "Sales Order ID", "External Reference", "Total", "Total (Currency)", "Cancellation Status"],
        ["Completed", "6192", "UNLHEINV261010", "578816318.19", "NGN", "Not Canceled"],
        ["Open", "6280", "UNLREINV260908", "37975496.63", "NGN", "Canceled"],
    ])
    rows = upload_file.read_sales_order_list(data)
    assert [r["Sales Order ID"] for r in rows] == ["6192", "6280"]
    assert rows[0]["External Reference"] == "UNLHEINV261010"
    assert rows[1]["Cancellation Status"] == "Canceled"


def test_other_files_are_not_a_list():
    assert upload_file.read_sales_order_list(b"not a zip") is None
    assert upload_file.read_sales_order_list(_xlsx([["Sales Order ID:", ""], ["External Reference:", "X"]])) is None
