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
    ns = {"__name__": "ti", **{n: object for n in ("DebitNote", "DebitNotePayment", "Invoice", "InvoicePayment", "LocationInvoice", "LocationInvoicePayment", "Receipt", "TrackerImport", "TrackerRow")}}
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
    b = wb.create_sheet("Helix outstanding")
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


def test_new_invoice_from_tracker_rows():
    import types
    from decimal import Decimal

    ns = _load()
    ns["_client_for"] = lambda number, ids: types.SimpleNamespace(id=5, code="SNEPCO")
    assert ns["_period"](datetime(2026, 3, 1)) == "MARCH 2026"
    assert ns["_period"]("Mar-26") == "MARCH 2026"
    assert ns["_month_end"]("FEBRUARY 2026") == "2026-02-28"

    v, why = ns["new_invoice"]("OUT_INV", {"month": "Mar 2026", "serviceType": "Catering", "invoicedUsd": 1075,
                                          "valueUsd": 1000, "submittedDate": datetime(2026, 4, 2)},
                               "UNLSNEPCO260301", {5})
    assert why is None
    assert v["currency"] == "USD" and v["total"] == Decimal("1075") and v["vat"] == Decimal("75")
    assert v["period"] == "MARCH 2026" and v["invoice_date"] == "2026-04-02" and v["source"] == "TRACKER"

    v, _ = ns["new_invoice"]("BH_PAID", {"invoiceAmount": 1000, "markup": 100, "vat": 82.5, "gross": 1182.5,
                                         "currency": "USD", "invoiceDate": "2026-01-31"}, "UNLBORR260101", {5})
    assert v["service_charge"] == Decimal("100") and v["markup_percent"] == Decimal("10.00")
    assert v["total"] == Decimal("1182.5") and v["invoice_date"] == "2026-01-31"

    v, why = ns["new_invoice"]("OUT_INV", {"invoicedNgn": 5, "invoicedUsd": 5}, "UNLX260101", {5})
    assert v is None and "both" in why


def test_paid_on_upload_and_outstanding_rows():
    ns = _load()
    sheets = [
        ("Outstanding Invoices USD", "OUT_INV", [{"invoiceNumber": "UNLA260101"}]),
        ("Payment Analysis USD", "PAID", [{"invoiceNumber": "UNLA260102", "status": "PAID"},
                                          {"invoiceNumber": "UNLA260103", "status": "Part paid"}]),
    ]
    assert ns["paid_on_upload"](sheets) == {"UNLA260102"}
    assert ns["_outstanding_row"]("OUT_INV", {})
    assert not ns["_outstanding_row"]("PAID", {})
    assert ns["_outstanding_row"]("BH_OUT", {"paymentDate": None})
    assert not ns["_outstanding_row"]("BH_OUT", {"paymentDate": "2026-12-10"})


def test_borr_sheet_roles_come_from_the_name():
    """BORR layout: same columns on every tab; the tab name says what it is (typos included).
    A tab whose name says nothing is "all invoices", which never marks anything paid or unpaid."""
    ns = _load()
    usd = [h.replace("(NGN)", "(USD)") for h in BH_OUT]
    k = ns["_kind"]
    heads = [ns["_norm"](h) for h in usd]
    assert k(heads, "USD") == "BH_ALL"
    assert k(heads, "OUSTANADING INVOICES - USD") == "BH_OUT"
    assert k(heads, "PAYMENT ANALYSIS_USD") == "BH_PAID"
    assert k(heads + ["aging days"], "OUSTANADING INVOICES - USD") == "BH_OUT"
    assert not ns["_outstanding_row"]("BH_ALL", {})
    assert not ns["_outstanding_row"]("BH_OUT", {"remark": "PAID"})
