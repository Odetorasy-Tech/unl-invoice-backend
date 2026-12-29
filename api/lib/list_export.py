"""
Excel downloads of the app's lists: the same list, with the same filters, as a styled workbook
(api/lib/xlsx_report.py). A list view gets it by adding @exportable("<name>") under @api_view;
the page asks for it with ?format=xlsx (export=1 lets the view drop its page limit).

Columns: (key, header, width); a key may be a dotted path ("totalSeValue.USD"). A key in MONEY
is formatted as money; date strings become real dates.
"""
import functools

from django.http import HttpResponse
from django.utils import timezone

from api.lib.xlsx_report import build_report

SPECS = {
    "documents": ("Documents", "rows", [
        ("number", "Number", 22), ("kind", "Type", 16), ("clientCode", "Client", 10), ("clientName", "Client name", 28),
        ("sub", "Description", 36), ("date", "Date", 12), ("sentDate", "Sent", 12), ("dueDate", "Due", 12),
        ("currency", "Cur", 6), ("total", "Total", 16), ("stage", "Stage", 14), ("paid", "Paid", 8),
    ], {"total"}),
    "invoices": ("Invoices", None, [
        ("invoiceNumber", "Invoice", 22), ("invoiceDate", "Date", 12), ("clientCode", "Client", 10),
        ("clientName", "Client name", 28), ("description", "Description", 36), ("poNumber", "PO", 14),
        ("seNumber", "SE", 14), ("currency", "Cur", 6), ("subTotalB", "Before VAT", 16), ("vat", "VAT", 14),
        ("total", "Total", 16), ("sentDate", "Sent", 12), ("paid", "Paid", 8),
    ], {"subTotalB", "vat", "total"}),
    "debit_notes": ("Debit notes", None, [
        ("debitNoteNumber", "Debit note", 22), ("date", "Date", 12), ("clientCode", "Client", 10),
        ("clientName", "Client name", 28), ("description", "Description", 40), ("currency", "Cur", 6),
        ("amount", "Amount", 16), ("sentDate", "Sent", 12), ("paid", "Paid", 8), ("paidDate", "Paid on", 12),
    ], {"amount"}),
    "wccs": ("WCCs", None, [
        ("wccNumber", "WCC", 18), ("wccType", "Type", 10), ("clientCode", "Client", 10), ("poNumber", "PO", 14),
        ("wellName", "Well", 18), ("jobDescription", "Job", 36), ("serviceEntryNumber", "SE", 14),
        ("totalUsd", "Total USD", 16), ("totalNgn", "Total NGN", 18), ("seStatusLabel", "SE status", 18),
        ("createdAt", "Created", 12),
    ], {"totalUsd", "totalNgn"}),
    "service_entries": ("Service entries", None, [
        ("seNumber", "SE", 16), ("seDate", "Date", 12), ("clientName", "Client", 28), ("wccNumber", "WCC", 16),
        ("wccDescription", "WCC description", 32), ("poNumber", "PO", 14), ("effectiveUsd", "Value USD", 16),
        ("effectiveNgn", "Value NGN", 18), ("invoicedUsd", "Invoiced USD", 16), ("invoicedNgn", "Invoiced NGN", 18),
    ], {"effectiveUsd", "effectiveNgn", "invoicedUsd", "invoicedNgn"}),
    "receipts": ("Payments received", None, [
        ("internalId", "Payment ID", 16), ("receivedDate", "Received", 12), ("clientCode", "Client", 10),
        ("clientName", "Client name", 28), ("currency", "Cur", 6), ("amount", "Amount", 16),
        ("bankReference", "Bank reference", 20), ("paymentAdviceNumber", "Advice", 18), ("status", "Status", 16),
    ], {"amount"}),
    "payment_advices": ("Payment advices", None, [
        ("internalId", "Our ID", 15), ("sourceLabel", "Type", 16), ("clientAdviceNumber", "Client's number", 18),
        ("clientCode", "Client", 10), ("clientName", "Client name", 28), ("adviceDate", "Date", 12),
        ("currency", "Cur", 6), ("amount", "Net", 16), ("paymentId", "Payment ID", 16), ("cancelledAt", "Cancelled", 12),
    ], {"amount"}),
    "reconcile": ("Reconciliation", "docs", [
        ("number", "Document", 18), ("title", "Description", 32), ("raised", "Raised", 12), ("statusLabel", "Status", 18),
        ("originalValue.USD", "Value USD", 15), ("originalValue.NGN", "Value NGN", 17),
        ("coveredByOwnSes.USD", "Covered USD", 15), ("coveredByOwnSes.NGN", "Covered NGN", 17),
        ("outstanding.USD", "Outstanding USD", 16), ("outstanding.NGN", "Outstanding NGN", 18),
        ("excessGenerated.USD", "Excess USD", 15), ("excessGenerated.NGN", "Excess NGN", 17),
        ("availableExcess.USD", "Available USD", 15), ("availableExcess.NGN", "Available NGN", 17),
        ("seCount", "SEs", 6),
    ], {"originalValue.USD", "originalValue.NGN", "coveredByOwnSes.USD", "coveredByOwnSes.NGN", "outstanding.USD",
        "outstanding.NGN", "excessGenerated.USD", "excessGenerated.NGN", "availableExcess.USD", "availableExcess.NGN"}),
    "excess": ("Excess explained", "logged", [
        ("seNumber", "SE", 16), ("component", "Component", 30), ("reasonLabel", "Why", 24), ("currency", "Cur", 6),
        ("allowedQty", "Allowed", 10), ("billedQty", "Billed", 10), ("excessQty", "Extra", 10), ("unit", "Unit", 8),
        ("unitRate", "Unit rate", 14), ("amount", "Amount", 16), ("note", "Note", 30),
    ], {"unitRate", "amount"}),
}


def _get(row, key):
    v = row
    for part in key.split("."):
        v = v.get(part) if isinstance(v, dict) else None
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, str) and len(v) > 10 and v[4:5] == "-" and "T" in v:
        return v[:10]
    return v


def wants_xlsx(request) -> bool:
    return request.method == "GET" and request.query_params.get("format") == "xlsx"


def to_xlsx(name: str, data, title: str | None = None) -> HttpResponse:
    sheet, path, columns, money = SPECS[name]
    rows = data.get(path, []) if (path and isinstance(data, dict)) else (data if isinstance(data, list) else [])
    if rows and isinstance(rows[0], dict) and "clientId" in rows[0] and "clientName" not in rows[0]:
        from api.models import Client

        names = {c.id: (c.code, c.name) for c in Client.objects.filter(id__in={r.get("clientId") for r in rows})}
        rows = [{**r, "clientCode": names.get(r.get("clientId"), ("", ""))[0],
                 "clientName": names.get(r.get("clientId"), ("", ""))[1]} for r in rows]
    flat = [{k: _get(r, k) for k, _, _ in columns} for r in rows]
    title = title or sheet
    data = build_report(f"{title} - {timezone.localdate():%d %b %Y}", columns, flat, money)
    resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{title.replace(" ", "_")}_{timezone.localdate():%Y%m%d}.xlsx"'
    return resp


def exportable(name: str):
    """Under @api_view: ?format=xlsx returns the list as Excel instead of JSON."""
    def wrap(view):
        @functools.wraps(view)
        def inner(request, *args, **kwargs):
            resp = view(request, *args, **kwargs)
            if wants_xlsx(request) and getattr(resp, "status_code", 500) == 200 and hasattr(resp, "data"):
                return to_xlsx(name, resp.data)
            return resp
        return inner
    return wrap
