"""{{placeholder}} substitution for email subjects and bodies."""
import re

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z][A-Za-z0-9_]*)\s*\}\}")

# What each document type offers. Shown in Settings so people know what to type.
PLACEHOLDERS = {
    "INVOICE": {
        "invoiceNumber": "Invoice number",
        "invoiceDate": "Invoice date, e.g. 1st June, 2026",
        "dueDate": "Due date (if sent)",
        "clientName": "Client name",
        "clientCode": "Client code",
        "period": "Billing period",
        "description": "Invoice description / first line item",
        "currency": "Currency (NGN/USD)",
        "amountDue": "Amount payable on this invoice, e.g. 4,028.84",
        "total": "Full invoice total",
        "poNumber": "PO number",
        "nonPoRefNo": "Non-PO reference",
        "rigWellName": "Rig / well name",
        "senderName": "Name of the person sending",
        "senderPosition": "Position of the person sending",
        "companyName": "Your company name",
    },
    "LOCATION_INVOICE": {
        "invoiceNumbers": "All invoice numbers in the batch, comma separated",
        "invoiceList": "One line per invoice: number, currency and amount",
        "invoiceDate": "Invoice date",
        "clientName": "Client name",
        "clientCode": "Client code",
        "locationName": "Location name",
        "kind": "Rig Rate or Catering",
        "period": "Billing period",
        "poNumber": "PO number",
        "seNumber": "Service entry number",
        "senderName": "Name of the person sending",
        "senderPosition": "Position of the person sending",
        "companyName": "Your company name",
    },
    "WCC": {
        "wccNumber": "WCC number",
        "jobDescription": "Job description",
        "wellName": "Well name",
        "wccType": "Normal, Rig Rate or Catering",
        "poNumber": "PO number",
        "serviceEntryNumber": "Service entry number",
        "clientName": "Client name",
        "clientCode": "Client code",
        "totalUsd": "Total in USD",
        "totalNgn": "Total in NGN",
        "senderName": "Name of the person sending",
        "senderPosition": "Position of the person sending",
        "companyName": "Your company name",
    },
    "REMINDER": {
        "clientName": "Client name",
        "clientCode": "Client code",
        "overdueList": "One line per overdue invoice: number, date, due date, days overdue, amount outstanding",
        "totalOverdue": "Total overdue per currency, e.g. USD 12,000.00; NGN 3,500,000.00",
        "count": "Number of overdue invoices",
        "asOf": "Today's date",
        "senderName": "Name of the person sending",
        "senderPosition": "Position of the person sending",
        "companyName": "Your company name",
    },
}


def render(text: str, values: dict) -> str:
    """Known placeholders are replaced (missing values -> empty); unknown ones are left as typed."""

    def sub(m):
        key = m.group(1)
        if key in values:
            v = values[key]
            return "" if v is None else str(v)
        return m.group(0)

    return PLACEHOLDER.sub(sub, text or "")


def unknown_placeholders(text: str, document_type: str):
    allowed = PLACEHOLDERS.get(document_type, {})
    return sorted({m.group(1) for m in PLACEHOLDER.finditer(text or "") if m.group(1) not in allowed})
