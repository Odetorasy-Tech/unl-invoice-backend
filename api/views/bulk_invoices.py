"""
NEW: bulk-create general invoices from an Excel (or CSV) sheet, using the
client CODE instead of picking the client.

One row per line item. Rows with the same "Invoice group" become one
invoice. Invoice-level columns are read from the group's first row.
The app always gives the invoice number, by the same rule as the form:
UNL<code>INV<yy><mm><seq> (SNEPCO: UNL<code><yy><mm><seq>; pro forma:
UNL<code>PF<yy><mm><seq>), where yy/mm is the period (service month).
An "Invoice number" column in an old template is ignored.

POST /api/invoices/bulk?dryRun=true  -> checks and shows what would be created
POST /api/invoices/bulk              -> creates all, or nothing if any row is wrong
GET  /api/invoices/bulk/template     -> the Excel template
"""
from django.utils import timezone
import csv
import io
import re
from collections import OrderedDict
from datetime import date, datetime
from decimal import Decimal

from django.db import transaction
from django.http import HttpResponse
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from api.lib import banks
from api.lib import business
from api.lib.calc import calc_invoice_totals
from api.lib.errors import ApiError
from api.lib.validate import parse
from api.models import Client, Invoice, LocationInvoice

from .invoices import InvoiceBody, create_invoices, find_duplicates, serialize_invoice

MAX_ROWS = 2000
MAX_BYTES = 5 * 1024 * 1024
MONTHS = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST",
          "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"]

# (key, header, width, required, note)
COLUMNS = [
    ("group", "Invoice group", 12, True, "Same value on every line of one invoice, e.g. 1, 1, 2"),
    ("client", "Client code", 12, True, "e.g. BORR, HELIX, SNEPCO"),
    ("date", "Invoice date", 13, True, "YYYY-MM-DD or a date cell"),
    ("type", "Type", 9, False, "PO, NON_PO or NONE. Blank = PO if a PO number is given, else NONE"),
    ("po", "PO number", 16, False, ""),
    ("nonpo", "Non-PO ref", 14, False, ""),
    ("se", "SE number", 14, False, ""),
    ("contract", "Contract no", 16, False, ""),
    ("rig", "Rig / well", 18, True, ""),
    ("period", "Period", 15, False, "Month of service, e.g. MARCH 2026 (Mar 2026, 03/2026 or a date also work). Blank = invoice date's month"),
    ("description", "Invoice description", 30, False, ""),
    ("currency", "Currency", 10, True, "NGN or USD"),
    ("markup", "Markup %", 10, False, "Blank = the default in Settings. Use 0 for none. Any percentage, e.g. 12.5"),
    ("markupamt", "Markup amount", 14, False, "A set service charge instead of a %. Leave Markup % blank"),
    ("proforma", "Pro forma", 10, False, "Y = pro forma (PF number, no bank details). Blank = N"),
    ("vatsub", "VAT on subtotal", 14, False, "Y or N. Blank = N"),
    ("split", "Split", 18, False, "Blank = no split. e.g. NGN 50; USD 50"),
    ("line", "Line description", 40, True, "One line item per row"),
    ("qty", "Qty", 8, True, ""),
    ("rate", "Rate", 14, True, ""),
]
HEADER_TO_KEY = {re.sub(r"[^a-z0-9]", "", h.lower()): k for k, h, *_ in COLUMNS}


# ---------------------------------------------------------------- template


@api_view(["GET"])
def template(request):
    wb = Workbook()
    ws = wb.active
    ws.title = "Invoices"
    ws.append([h for _, h, *_ in COLUMNS])
    for i, (_, _, width, required, note) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=i)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3864" if required else "5B7DB1")
        ws.column_dimensions[get_column_letter(i)].width = width
    example = {"group": 1, "client": "BORR", "date": timezone.localdate().isoformat(), "type": "PO", "po": "4500012345",
               "rig": "BORR NORVE", "currency": "USD", "markup": 10, "vatsub": "N", "proforma": "N"}
    for line, qty, rate in (("Manpower supply - Technician", 30, 450), ("Manpower supply - Supervisor", 30, 650)):
        row = dict(example, line=line, qty=qty, rate=rate)
        ws.append([row.get(k, "") for k, *_ in COLUMNS])
    ws.freeze_panes = "A2"
    letter = {k: get_column_letter(i) for i, (k, *_) in enumerate(COLUMNS, start=1)}
    for key, values in (("type", "PO,NON_PO,NONE"), ("currency", "NGN,USD"), ("vatsub", "Y,N"), ("proforma", "Y,N")):
        col = letter[key]
        dv = DataValidation(type="list", formula1=f'"{values}"', allow_blank=True)
        dv.add(f"{col}2:{col}{MAX_ROWS + 1}")
        ws.add_data_validation(dv)

    help_ws = wb.create_sheet("How to fill")
    help_ws.append(["Column", "Required", "Notes"])
    for c in help_ws[1]:
        c.font = Font(bold=True)
    for _, h, _, required, note in COLUMNS:
        help_ws.append([h, "Yes" if required else "", note])
    help_ws.append([])
    help_ws.append(["One row per line item. Rows with the same Invoice group become one invoice;"])
    help_ws.append(["the invoice columns (client, date, PO...) are read from the group's first row."])
    help_ws.append(["The app gives every invoice its number (same rule as the form). There is no number column."])
    help_ws.append(["Delete the two example rows before uploading."])
    help_ws.column_dimensions["A"].width = 22
    help_ws.column_dimensions["C"].width = 70

    out = io.BytesIO()
    wb.save(out)
    resp = HttpResponse(out.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="Bulk_Invoice_Template.xlsx"'
    return resp


# ---------------------------------------------------------------- reading


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _read_rows(upload):
    name = (upload.name or "").lower()
    data = upload.read()
    if len(data) > MAX_BYTES:
        raise ApiError("File is larger than 5 MB", 400)
    if name.endswith(".csv"):
        text = data.decode("utf-8-sig", errors="replace")
        raw = list(csv.reader(io.StringIO(text)))
    elif name.endswith((".xlsx", ".xlsm")):
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:  # noqa: BLE001
            raise ApiError("Could not open the Excel file", 400)
        ws = wb.worksheets[0]
        raw = [list(r) for r in ws.iter_rows(values_only=True)]
    else:
        raise ApiError("Upload the .xlsx template (or a .csv with the same columns)", 400)

    if not raw:
        raise ApiError("The file is empty", 400)
    keys = [HEADER_TO_KEY.get(re.sub(r"[^a-z0-9]", "", _cell(h).lower())) for h in raw[0]]
    missing = [h for k, h, _, req, _ in COLUMNS if req and k not in keys]
    if missing:
        raise ApiError(f"Missing column(s): {', '.join(missing)}. Use the template.", 400)

    rows = []
    for n, values in enumerate(raw[1:], start=2):
        r = {k: _cell(v) for k, v in zip(keys, values) if k}
        if not any(r.values()):
            continue
        r["_row"] = n
        rows.append(r)
    if not rows:
        raise ApiError("No rows found under the header", 400)
    if len(rows) > MAX_ROWS:
        raise ApiError(f"At most {MAX_ROWS} rows per upload", 400)
    return rows


def _num(value, label, errors, row):
    try:
        return float(Decimal(value.replace(",", "")))
    except Exception:  # noqa: BLE001
        errors.append(f"Row {row}: {label} '{value}' is not a number")
        return None


def _date(value, errors, row):
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(value[:10], fmt).date()
        except ValueError:
            continue
    errors.append(f"Row {row}: invoice date '{value}' is not a date (use YYYY-MM-DD)")
    return None


def _splits(value, errors, row):
    """'NGN 50; USD 50' -> [{"payableIn": "NGN", "percent": 50}, ...]"""
    out = []
    for part in re.split(r"[;,/]", value):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(NGN|USD)\s*[:=]?\s*([\d.]+)\s*%?", part, re.I)
        if not m:
            errors.append(f"Row {row}: split '{part}' should look like 'NGN 50'")
            continue
        out.append({"payableIn": m.group(1).upper(), "percent": float(m.group(2))})
    return out


# ---------------------------------------------------------------- numbering


def _prefix(client_code, year: int, month: int, proforma=False, client=None):
    """Same as the form (lib/invoice-utils.ts buildInvoicePrefix): the client's number style setting."""
    from api.lib import business

    if client is None:
        client = Client.objects.filter(code=client_code).first()
    return business.number_prefix(client_code, year, month, proforma, client)


def _period_month(period: str):
    """(year, month) from 'MARCH 2026' / 'Mar 2026', else None."""
    d = re.match(r"\s*(\d{4})-(\d{1,2})", period or "")  # a date cell, e.g. 2026-03-01
    if d and 1 <= int(d.group(2)) <= 12:
        return int(d.group(1)), int(d.group(2))
    d = re.match(r"\s*(\d{1,2})[/\-.](\d{4})\s*$", period or "")  # 03/2026
    if d and 1 <= int(d.group(1)) <= 12:
        return int(d.group(2)), int(d.group(1))
    m = re.match(r"\s*([A-Za-z]+)[\s,\-]*(\d{4})", period or "")
    if not m:
        return None
    name = next((i for i, x in enumerate(MONTHS, start=1) if x.startswith(m.group(1).upper()[:3])), None)
    return (int(m.group(2)), name) if name else None


class Numbers:
    """Next free numbers per prefix, counting invoices and location invoices."""

    def __init__(self):
        self.used = set(Invoice.all_objects.values_list("invoice_number", flat=True)) | set(
            LocationInvoice.objects.values_list("invoice_number", flat=True)
        )
        self.top = {}

    def reserve(self, prefix, count):
        """Returns the first of `count` consecutive numbers under prefix."""
        if prefix not in self.top:
            top = 0
            for n in self.used:
                if n and n.startswith(prefix) and n[len(prefix):].isdigit():
                    top = max(top, int(n[len(prefix):]))
            self.top[prefix] = top
        first = self.top[prefix] + 1
        self.top[prefix] += count
        for i in range(count):
            self.used.add(f"{prefix}{first + i:02d}")
        return f"{prefix}{first:02d}"



# ---------------------------------------------------------------- build


def _build(rows):
    """Groups rows into invoice bodies. Returns (plans, errors)."""
    clients = {c.code.upper(): c for c in Client.objects.all()}
    groups = OrderedDict()
    for r in rows:
        key = r.get("group") or f"row{r['_row']}"
        groups.setdefault(key, []).append(r)

    numbers = Numbers()
    plans, errors, warnings = [], [], []
    for key, lines in groups.items():
        head, row = lines[0], lines[0]["_row"]
        errs = []
        client = clients.get(head.get("client", "").upper())
        if not client:
            errs.append(f"Row {row}: unknown client code '{head.get('client', '')}'")
        d = _date(head.get("date", ""), errs, row) if head.get("date") else None
        if not head.get("date"):
            errs.append(f"Row {row}: invoice date is required")
        currency = head.get("currency", "").upper()
        if currency not in ("NGN", "USD"):
            errs.append(f"Row {row}: currency must be NGN or USD")
        if not head.get("rig"):
            errs.append(f"Row {row}: rig / well is required")
        po = head.get("po") or None
        inv_type = (head.get("type") or ("PO" if po else "NONE")).upper().replace("-", "_").replace(" ", "_")
        if inv_type not in ("PO", "NON_PO", "NONE"):
            errs.append(f"Row {row}: type must be PO, NON_PO or NONE")
        markup_amount = _num(head["markupamt"], "markup amount", errs, row) if head.get("markupamt") else None
        if markup_amount is not None and markup_amount < 0:
            errs.append(f"Row {row}: markup amount cannot be negative")
        if markup_amount is not None and head.get("markup"):
            errs.append(f"Row {row}: give Markup % or Markup amount, not both")
        default_markup = float(business.company_profile()["defaultMarkupPercent"])
        markup = _num(head["markup"], "markup %", errs, row) if head.get("markup") else (0.0 if markup_amount else default_markup)
        if markup is not None and not 0 <= markup <= 100:
            errs.append(f"Row {row}: markup % must be between 0 and 100")
        proforma = (head.get("proforma") or "N").strip().upper() in ("Y", "YES", "TRUE", "1")
        vat_sub = (head.get("vatsub") or "N").strip().upper() in ("Y", "YES", "TRUE", "1")
        splits = _splits(head["split"], errs, row) if head.get("split") else []
        if splits and abs(sum(s["percent"] for s in splits) - 100) > 0.001:
            errs.append(f"Row {row}: split percentages must add up to 100")

        items = []
        for i, line in enumerate(lines, start=1):
            if not line.get("line"):
                errs.append(f"Row {line['_row']}: line description is required")
            qty = _num(line.get("qty") or "0", "qty", errs, line["_row"])
            rate = _num(line.get("rate") or "0", "rate", errs, line["_row"])
            if qty == 0 or rate == 0:
                errs.append(f"Row {line['_row']}: qty and rate are required and cannot be 0")
            items.append({"serialNo": i, "description": line.get("line", ""), "qty": qty or 0, "rate": rate or 0})
            for field in ("client", "date", "currency", "po", "split", "proforma"):
                if line.get(field) and head.get(field) and line[field].upper() != head[field].upper():
                    errs.append(f"Row {line['_row']}: {field} differs from row {row} of the same invoice group")

        if errs:
            errors += errs
            continue

        count = max(1, len(splits))
        given = head.get("period", "")
        if given and not _period_month(given):
            errors.append(f"Row {row}: period '{given}' is not a month, use e.g. MARCH 2026")
            continue
        year, month = _period_month(given) if given else (d.year, d.month)
        period = f"{MONTHS[month - 1]} {year}"  # always stored like the form: MARCH 2026
        number = numbers.reserve(_prefix(client.code, year, month, proforma, client), count)

        body = {
            "invoiceNumber": number,
            "invoiceDate": d.isoformat(),
            "invoiceType": inv_type,
            "clientId": client.id,
            "poNumber": po,
            "nonPoRefNo": head.get("nonpo") or None,
            "seNumber": head.get("se") or None,
            "description": head.get("description") or None,
            "rigWellName": head["rig"],
            "period": period,
            "contractNo": head.get("contract") or None,
            "currency": currency,
            "markupPercent": markup,
            "applyVatOnSubtotal": vat_sub,
            "lineItems": items,
            "isProforma": proforma,
        }
        if markup_amount is not None:
            body["markupAmount"] = markup_amount
        if splits:
            body["splits"] = splits

        # Bank accounts must exist (client default for the currency, or any active one). Pro formas have none.
        if not proforma:
            try:
                for cur in [s["payableIn"] for s in splits] or [currency]:
                    banks.resolve_bank(client.id, cur, None)
            except ApiError as exc:
                errors.append(f"Row {row}: {exc.detail}")
                continue

        t = calc_invoice_totals(
            [{"qty": i["qty"], "rate": i["rate"], "amount": i["qty"] * i["rate"]} for i in items],
            Decimal(str(markup)),
            vat_sub,
            Decimal(str(markup_amount)) if markup_amount is not None else None,
            business.vat_rate(),
        )
        dupes = [] if proforma else find_duplicates(client.id, period, t["total"], po or "", currency)
        warnings += [f"Row {row}: looks like {x['invoiceNumber']} ({x['reason']})" for x in dupes]
        plans.append(
            {
                "group": key,
                "row": row,
                "body": body,
                "clientCode": client.code,
                "invoiceNumber": number,
                "invoiceCount": count,
                "lines": len(items),
                "currency": currency,
                "split": head.get("split") or "",
                "proforma": proforma,
                "period": period,
                "total": float(t["total"]),
                "possibleDuplicates": [x["invoiceNumber"] for x in dupes],
            }
        )
    return plans, errors, warnings


@api_view(["POST"])
@parser_classes([MultiPartParser, FormParser])
def bulk_create(request):
    upload = request.FILES.get("file")
    if not upload:
        raise ApiError("Attach the filled template as 'file'", 400)
    rows = _read_rows(upload)
    plans, errors, warnings = _build(rows)
    preview = [{k: v for k, v in p.items() if k != "body"} for p in plans]
    dry_run = request.query_params.get("dryRun") in ("1", "true", "yes")
    if errors or dry_run:
        return Response(
            {"created": 0, "invoices": preview, "errors": errors, "warnings": warnings, "ok": not errors},
            status=400 if errors and not dry_run else 200,
        )

    created = []
    with transaction.atomic():
        for p in plans:
            created += create_invoices(parse(InvoiceBody, p["body"]), request.user)
    return Response(
        {
            "created": len(created),
            "invoices": preview,
            "errors": [],
            "warnings": warnings,
            "ok": True,
            "ids": [i.id for i in created],
            "rows": [serialize_invoice(i) for i in created],
        },
        status=201,
    )
