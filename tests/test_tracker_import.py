"""Reading the offline tracker sheets (no database)."""
import io
import pathlib
import re
from datetime import datetime

from openpyxl import Workbook

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "tracker_import.py").read_text()


def _load():
    code = re.sub(r"^from api\.models import \([^)]*\)\n", "", SRC, flags=re.M | re.S)
    code = re.sub(r"^from (django|api)[^\n]*\n", "", code, flags=re.M)
    ns = {"__name__": "ti", **{n: object for n in ("DebitNote", "DebitNotePayment", "Invoice", "InvoicePayment", "LocationInvoice", "LocationInvoicePayment", "TrackerImport", "TrackerRow")}}
    exec(compile(code, "tracker_import.py", "exec"), ns)
    return ns


OUT_INV = ["S/N", "Month of Service", "Type of Service", "Customer Name", " Value of Work Done (Naira) ",
           " Value of Work Done (USD) ", " Invoiced Amount submitted (Naira)  ", " Invoiced Amount submitted (USD)  ",
           " Invoice Number ", "Invoice Submission Date ", "Expected Payment Date", "No of Days"]
PAID = ["S/No", "Month of Service", "Type of Service", "Customer Name", " Value of Work Done (Naira) ",
        " Value of Work Done (USD) ", " Invoiced Amount submitted (Naira) ", " Invoiced Amount submitted (USD) ",
        " Dollar  VAT ", " VAT(NGN) ", " Dollar  WHT ", " WHT(NGN) ", " Dollar  NCD ", " NCD (NGN) ",
        " Amount Receivable (Naira) ", " Amount Receivable (USD) ", "Submission date", "Expected Payment date",
        "Invoice No", "Status", "Remarks-Payment Advice", None, None]
BH_OUT = ["S/N", "Name", "Service Description", "Invoice Number", "Invoice Date", " Invoice Amount (NGN) ", " Mark Up ",
          " 7.5% Vat (NGN) ", " Gross Amount (NGN) ", " Submission Date ", "Payment Date", "No of Days",
          " WHT Deducted ", " NCD ", " Net Amount Receivable ", "Payment Date", "Bank", "Remark", "Aging"]
SENT_WCC = ["S/N", "Month of Service", "Type of Service", "Customer Name", "RIG", " Value of Work Done (Naira) ",
            " Value of Work Done (USD) ", " PFI Number ", "WCC Submission Date ", "PO recieved date", "No of Days"]
OUT_WCC = ["S/N", "Month of Service", "", "Customer Name", "RIG", " Value of Work Done (Naira) ",
           " Value of Work Done (USD) ", " SUBMISSION DATE "]


def _book():
    wb = Workbook()
    ws = wb.active
    ws.title = "Outstanding"
    ws.append(["SPDC TRACKER"])
    ws.append(OUT_INV)
    ws.append([1, "Oct-26", "Rig rate", "SPDC", 1000, 0, 1075, 0, "UNLREINV261006, UNLREINV261007",
               datetime(2026, 11, 3), "03/12/2026", 13])
    ws.append([None, None, None, "TOTAL", 1000])
    p = wb.create_sheet("Payment analysis")
    p.append(PAID)
    p.append([1, "Sep-26", "Catering", "SPDC", 0, 100, 0, 107.5, 7.5, 0, 0.5, 0, 0.1, 0, 0, 106.9,
              "01/10/2026", "31/10/2026", "UNLREINV260901", "PAID", "PA-77812", datetime(2026, 11, 20), "via Zenith"])
    b = wb.create_sheet("Helix")
    b.append(BH_OUT)
    b.append([1, "HELIX", "Reimbursement", "UNLHEINV261104", "2026-11-04", 500, 50, 3.75, 553.75, "05/11/2026",
              "05/12/2026", 10, 2.5, 0.5, 550.75, "10/12/2026", "Zenith", "", 5])
    w = wb.create_sheet("WCC")
    w.append(SENT_WCC)
    w.append([1, "Nov-26", "Drilling", "SNEPCO", "Q7000", 0, 900, "PFI-22", "02/12/2026", "", 14])
    o = wb.create_sheet("WCC out")
    o.append(OUT_WCC)
    o.append([1, "Nov-26", None, "SNEPCO", "Q7000", 0, 500, "05/12/2026"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_reads_every_sheet_kind():
    ns = _load()
    sheets = {kind: rows for _, kind, rows in ns["read_workbook"](_book())}
    assert set(sheets) == {"OUT_INV", "PAID", "BH_OUT", "SENT_WCC", "OUT_WCC"}
    out = sheets["OUT_INV"]
    assert len(out) == 1  # the TOTAL line is skipped
    assert ns["invoice_numbers"](out[0]["invoiceNumber"]) == ["UNLREINV261006", "UNLREINV261007"]
    assert ns["_date"](out[0]["submittedDate"]) == "2026-11-03"
    assert ns["_date"](out[0]["expectedDate"]) == "2026-12-03"
    bh = sheets["BH_OUT"][0]
    assert ns["_date"](bh["expectedDate"]) == "2026-12-05" and ns["_date"](bh["paymentDate"]) == "2026-12-10"
    assert ns["_is_paid_row"]("BH_OUT", bh)
    assert sheets["SENT_WCC"][0]["pfiNumber"] == "PFI-22"
    assert sheets["OUT_WCC"][0]["rig"] == "Q7000"


def test_payment_values():
    ns = _load()
    sheets = {kind: rows for _, kind, rows in ns["read_workbook"](_book())}
    gross, wht, ncd, net = ns["_payment_values"]("PAID", sheets["PAID"][0], "USD")
    assert (float(gross), float(wht), float(ncd), float(net)) == (107.5, 0.5, 0.1, 106.9)
    assert ns["_is_paid_row"]("PAID", {"status": "Part paid"}) is False
    paid = sheets["PAID"][0]
    assert paid["paymentDate"] == "2026-11-20" and paid["paymentAdvice"] == "PA-77812 via Zenith"
