"""Render sample PDFs to /tmp/pdfout for a visual check: python scripts/sample_pdfs.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.pdf.invoices import invoice_pdf, location_invoice_pdf  # noqa: E402

OUT = Path("/tmp/pdfout")
OUT.mkdir(exist_ok=True)
client = {
    "code": "BORR",
    "name": "Borr International Operations Inc (Nigeria)",
    "addressLines": ["Trust Company Complex", "Ajeltake Road, Ajeltake Island,", "Majuro Marshall Islands MH96960"],
}
snap = {
    "currency": "USD", "bankName": "Access Bank Plc", "bankAddress": "Plot 999c Danmole St, VI Lagos",
    "swiftCode": "ABNGNGLA", "abaNumber": "021-000-089", "correspondentBankName": "Citibank New York",
    "correspondentBankAddress": "111 Wall Street, New York", "correspondentSwiftCode": "CITIUS33",
    "correspondentAccountNumber": "36145842", "accountName": "Uniterm Nigeria Limited", "accountNumber": "0001259207",
}
items = [
    {"serialNo": i + 1, "description": f"Purchase of item {i + 1} with a long description that wraps", "qty": 2, "rate": 1500.5, "amount": 3001}
    for i in range(3)
]
inv = {
    "invoiceNumber": "UNLBDINV260521", "invoiceDate": "2026-06-01", "invoiceType": "PO", "poNumber": "P228406",
    "seNumber": "SE1", "rigWellName": "NATT", "period": "May 2026", "contractNo": "C-1", "currency": "USD",
    "markupPercent": 10, "lineItems": items, "subTotalA": 9003, "serviceCharge": 900.3, "subTotalB": 9903.3,
    "vat": 67.52, "total": 9970.82, "isSplit": True, "splitPercent": 40, "splitCurrency": "USD",
    "splitAmount": 3961.32, "bankAccountSnapshot": snap, "preparedBy": "Vera Ogochukwu Ebere",
    "preparedByPosition": "Account Receivable Supervisor",
}
(OUT / "inv.pdf").write_bytes(invoice_pdf(inv, client))
(OUT / "inv_long.pdf").write_bytes(invoice_pdf(dict(inv, lineItems=items * 12), client))
loc = {
    "invoiceNumber": "H-RR-1", "invoiceDate": "2026-06-01", "kind": "RIG_RATE", "locationName": "Hilong 16",
    "period": "May 2026", "poNumber": "PO77", "seNumber": None,
    "rateLines": [{"rateName": "Operating rate", "hoursWorked": 303.024, "days": 12.626, "companySharePercent": 39.12,
                   "billableDays": 4.939, "dailyRate": 30500, "amount": 150639.5}],
    "subTotal": 150639.5, "splitPercent": 40, "splitAmount": 60255.8, "vat": 4519.19, "total": 64774.99,
    "bankAccountSnapshot": dict(snap, currency="NGN", correspondentBankName=None),
}
(OUT / "loc.pdf").write_bytes(location_invoice_pdf(loc, dict(client, code="H-PTP")))
print("written to", OUT)

from api.pdf.wcc import wcc_file_name, wcc_pdf  # noqa: E402

wcc = {
    "wccType": "RIG_RATE", "vendorNumber": "V123", "vendorName": "Unterm Nigeria Limited", "agreementNo": "AG-1",
    "poNumber": "PO-9", "wellName": "Hilong 16", "networkAct": "N/A/1", "jobDescription": "Rig operating rate May 2026",
    "serviceEntryNumber": "SE-5", "totalUsd": "150639.50", "totalNgn": "0", "preparedByName": "Vera Ebere",
    "preparedByTitle": "AR Supervisor",
    "lineItems": [
        {"agreementServiceItemNumber": "10", "description": "Operating rate", "actualQty": "12.6260", "uom": "Day",
         "splitPercent": "39.12", "effectiveQty": "4.9390", "rateUsd": "30500.00", "amountUsd": "150639.50"},
    ],
}
(OUT / "wcc.pdf").write_bytes(wcc_pdf(wcc, {"name": "Shell Petroleum Development Company", "code": "SPDC"}))
(OUT / "wcc_simple.pdf").write_bytes(
    wcc_pdf(dict(wcc, wccType="NORMAL", lineItems=[dict(wcc["lineItems"][0], quantity="2")]), {"name": "Esso", "code": "ESSO"})
)
print(wcc_file_name(wcc))
