"""
Invoice and location-invoice PDFs. Line-for-line ports of the frontend's
generateInvoicePdf.tsx and generateLocationInvoicePdf.ts, so the emailed
PDF is the same document users download in the browser.

Inputs are the same camelCase dicts the API returns (serialize_invoice
etc.), plus the client dict, the user list and the signature image bytes.
"""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from api.lib.amount_words import spell_currency

from .jspdf import C, Doc, auto_table
from .letterhead import DEFAULT_LAYOUT, MARGIN_X, PAGE_WIDTH, decorate_pages, ensure_space, table_margin

FALLBACK_PREPARER = {"name": "Ezugwu Lawrence", "position": "Accountant (07066749339)"}
ATTENTION = "Attention: Accounts Payable Department"


# ---------------------------------------------------------------- helpers (match the TS ones)


def ordinal_date(date_str):
    if not date_str:
        return ""
    try:
        d = date.fromisoformat(str(date_str)[:10])
    except ValueError:
        return str(date_str)
    day = d.day
    suffix = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix} {d.strftime('%B')}, {d.year}"


def fmt(val):
    """toLocaleString('en-US', {min 2, max 4 decimals}) after rounding to 2dp."""
    if val is None or val == "":
        return "0.00"
    try:
        n = Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception:  # noqa: BLE001
        return "0.00"
    return f"{n:,.2f}"


def fmt4(val):
    """Location invoice fmt(): no pre-rounding, up to 4 decimals."""
    if val is None:
        return "0.00"
    n = Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    s = f"{n:,.4f}".rstrip("0")
    whole, _, frac = s.partition(".")
    return f"{whole}.{frac.ljust(2, '0')}"


def js_num(val):
    """How JS prints a number in a template string (12.5 not 12.50, 40 not 40.0)."""
    if val is None:
        return ""
    d = Decimal(str(val))
    if d == d.to_integral():
        return str(int(d))
    return format(d.normalize(), "f")


def wrap_text(text, max_len):
    words = (text or "").split(" ")
    lines, current = [], ""
    for word in words:
        if len(current + word) > max_len:
            if current:
                lines.append(current.strip())
                current = word + " "
            else:
                lines.append(word)
                current = ""
        else:
            current += word + " "
    if current:
        lines.append(current.strip())
    return lines or [""]


def user_display_name(u):
    full = " ".join(p for p in [u.get("firstName"), u.get("lastName")] if p).strip()
    return full or u.get("email") or ""


def resolve_position(info, users, fallback_position=None):
    snap = (info.get("preparedByPosition") or "").strip()
    if snap:
        return snap
    name = (info.get("preparedBy") or "").strip()
    if not name:
        return fallback_position or ""
    matches = [u for u in users if user_display_name(u).lower() == name.lower()]
    return (matches[0].get("position") or "").strip() if len(matches) == 1 else ""


def draw_prepared_by(doc: Doc, info, x, y, *, font, signature_bytes=None, font_size=None, gap=12, users=()):
    name = (info.get("preparedBy") or "").strip() or FALLBACK_PREPARER["name"]
    position = resolve_position(info, list(users), FALLBACK_PREPARER["position"])
    if signature_bytes:
        try:
            iw, ih = Doc.image_size(signature_bytes)
            scale = min((gap - 2) / ih, 40 / iw)
            doc.add_image(signature_bytes, x, y + 1, iw * scale, ih * scale)
        except Exception:  # noqa: BLE001 - unreadable image: print without it
            pass
    if font_size:
        doc.set_font_size(font_size)
    y += gap
    doc.set_font(font, "bold")
    doc.text(name, x, y)
    if position:
        y += 5
        doc.set_font(font, "normal")
        doc.text(position, x, y)
    return y


def client_flags(client):
    """The client's invoice layout (Settings -> Clients -> Invoice layout; api/lib/business.py)."""
    from api.lib import business

    p = business.client_profile(client)
    return {
        "tin": p["tinNumber"] or business.company_profile()["tinNumber"],
        "wellInBillTo": bool(p["wellNameInBillTo"]),
        "poLabel": p["poLabel"],
        "rigLabel": p["rigLabel"],
        "seBeside": bool(p["showSeBesidePo"]),
        "showPeriod": bool(p["showPeriod"]),
    }


def vat_line_label(invoice) -> str:
    """'7.5% Vat on Sub Mark Up (PHV...)' with the invoice's own rate and the company's VAT number."""
    from api.lib import business

    rate = invoice.get("vatRate")
    return business.vat_label(float(rate) * 100 if rate not in (None, "") else None)


def _bill_to(doc: Doc, client, y, contract_no, well_name, flags):
    doc.set_font_size(10)
    doc.set_font("helvetica", "normal")
    doc.text("BILL To:", MARGIN_X, y)
    doc.set_font("helvetica", "bold")
    name_lines = wrap_text(client.get("name") or "", 30)
    for i, line in enumerate(name_lines):
        doc.text(line, MARGIN_X + 16, y + i * 5)
    y += (len(name_lines) - 1) * 5
    doc.set_font("helvetica", "normal")
    address = list(client.get("addressLines") or [])
    from api.lib import business

    attention = business.company_profile()["attentionLine"] or ATTENTION
    if attention and not any("Attention:" in str(l) for l in address):
        address.append(attention)
    for i, line in enumerate(address):
        doc.text(str(line), MARGIN_X + 16, y + (i + 1) * 5)
    y += (len(address) + 1) * 5

    doc.set_font("helvetica", "bold")
    doc.text("TIN Number:", MARGIN_X, y + 3)
    doc.set_font("helvetica", "normal")
    doc.text(flags["tin"], MARGIN_X + 28, y + 3)
    doc.set_font("helvetica", "bold")
    doc.text("Contract No:", MARGIN_X, y + 8)
    doc.set_font("helvetica", "normal")
    doc.text(contract_no or "", MARGIN_X + 28, y + 8)
    if flags["wellInBillTo"]:
        doc.set_font("helvetica", "bold")
        doc.text("Well Name:", MARGIN_X, y + 13)
        doc.set_font("helvetica", "normal")
        doc.text(well_name or "", MARGIN_X + 28, y + 13)
    return y


def _bank_block(doc: Doc, snapshot, y, layout):
    rows = 1 + 2 + 2
    if snapshot.get("swiftCode"):
        rows += 1
    if snapshot.get("abaNumber"):
        rows += 1
    if snapshot.get("correspondentBankName"):
        rows += 2
        for k in ("correspondentBankAddress", "correspondentSwiftCode", "correspondentAccountNumber"):
            if snapshot.get(k):
                rows += 1
    y = ensure_space(doc, y, rows * 5 + 10, layout)

    doc.set_font_size(9)
    doc.set_font("times", "bold")
    doc.text("Naira Account" if snapshot.get("currency") == "NGN" else "Dollar Account", MARGIN_X, y)
    y += 5

    def bank_row(label, value, yy):
        doc.set_font("times", "bold")
        doc.text(label, MARGIN_X, yy)
        doc.set_font("times", "normal")
        doc.text(value or "", MARGIN_X + 35, yy)

    bank_row("Bank:", snapshot.get("bankName"), y)
    y += 5
    bank_row("Bank Address:", snapshot.get("bankAddress"), y)
    y += 5
    if snapshot.get("swiftCode"):
        bank_row("Swift Code:", snapshot["swiftCode"], y)
        y += 5
    if snapshot.get("abaNumber"):
        bank_row("ABA I.D:", snapshot["abaNumber"], y)
        y += 5
    if snapshot.get("correspondentBankName"):
        doc.set_font("times", "bold")
        doc.text("For Credit to:", MARGIN_X, y)
        doc.set_font("times", "normal")
        doc.text(snapshot["correspondentBankName"], MARGIN_X + 35, y)
        y += 5
        if snapshot.get("correspondentBankAddress"):
            bank_row("Bank Address:", snapshot["correspondentBankAddress"], y)
            y += 5
        if snapshot.get("correspondentSwiftCode"):
            bank_row("Swift Code:", snapshot["correspondentSwiftCode"], y)
            y += 5
        if snapshot.get("correspondentAccountNumber"):
            bank_row("Account Number:", snapshot["correspondentAccountNumber"], y)
            y += 5
    doc.set_font("times", "bold")
    if snapshot.get("correspondentBankName"):
        doc.text("For Final Credit to:", MARGIN_X, y)
        y += 5
    bank_row("Account Name:", snapshot.get("accountName"), y)
    y += 5
    bank_row("Account Number:", snapshot.get("accountNumber"), y)
    return y + 10


def _ref_label(flags, is_po):
    if not is_po:
        return "NON PO REF NO:"
    return flags["poLabel"]


def _meta_top(doc: Doc, invoice, top):
    right_x = PAGE_WIDTH / 2 + 10
    ry = top
    doc.set_font("times", "bold")
    doc.text("Invoice No:", right_x, ry)
    doc.set_font("times", "normal")
    doc.text(str(invoice.get("invoiceNumber") or ""), right_x + 30, ry)
    ry += 5
    doc.set_font("times", "bold")
    doc.text("Date:", right_x, ry)
    doc.set_font("times", "normal")
    doc.text(ordinal_date(invoice.get("invoiceDate")), right_x + 30, ry)
    return right_x, ry + 12


def _labelled(doc: Doc, label, value, x, y):
    doc.set_font("helvetica", "bold")
    doc.text(label, x, y)
    doc.set_font("helvetica", "normal")
    doc.text(str(value or ""), x + 30, y)


# ---------------------------------------------------------------- general invoice


def invoice_table(invoice):
    """Body rows of an invoice's line table (shared by the PDF and the Word copy)."""
    cur = invoice.get("currency") or "NGN"
    markup = invoice.get("markupPercent")
    markup = 10 if markup is None else markup
    has_markup = Decimal(str(markup)) > 0
    line_items = invoice.get("lineItems") or []
    bold_r = {"fontStyle": "bold", "halign": "right"}
    body = []
    for idx, item in enumerate(line_items):
        if idx == 0:
            heading = (invoice.get("description") or item.get("description") or "").upper()
            body.append(["", C(heading, colSpan=2, fontStyle="bold"), "", "", ""])
        body.append(
            [
                js_num(item.get("serialNo")),
                item.get("description") or "",
                js_num(item.get("qty")),
                C(fmt(item.get("rate")), **bold_r),
                C(fmt(item.get("amount")), **bold_r),
            ]
        )
    body.append(["", C("Sub-Total", halign="center", fontStyle="bold"), "", "", C(fmt(invoice.get("subTotalA")), **bold_r)])
    if has_markup:
        label = "Service Charge" if invoice.get("markupAmount") else f"{js_num(markup)}% Service Charge"
        body.append(["", C(label, fontStyle="bold"), "", "", C(fmt(invoice.get("serviceCharge")), **bold_r)])
        body.append(["", C("Sub Total B", halign="center", fontStyle="bold"), "", "", C(fmt(invoice.get("subTotalB")), **bold_r)])
    if invoice.get("isSplit") and invoice.get("splitPercent") is not None:
        body.append(["", "", "", "", ""])
        body.append(
            [
                "",
                C(f"{js_num(invoice['splitPercent'])}% Split — Payable in {invoice.get('splitCurrency')}", fontStyle="bold"),
                "",
                "",
                C(fmt(invoice.get("splitAmount")), **bold_r),
            ]
        )
        body.append(["", "", "", "", ""])
    body.append(["", C(vat_line_label(invoice), fontStyle="bold"), "", "", C(fmt(invoice.get("vat")), **bold_r)])

    if invoice.get("isSplit"):
        display_total = Decimal(str(invoice.get("splitAmount") or 0)) + Decimal(str(invoice.get("vat") or 0))
    else:
        display_total = Decimal(str(invoice.get("total") or 0))
    words = spell_currency(display_total, "Naira" if cur == "NGN" else "Dollars", "Kobo" if cur == "NGN" else "Cents")
    body.append(
        [
            C(words, colSpan=3, fontStyle="bold", valign="middle"),
            C("Total", halign="center", fontStyle="bold"),
            C(fmt(display_total), **bold_r),
        ]
    )

    return body


def invoice_pdf(invoice, client, users=(), signature_bytes=None) -> bytes:
    layout = DEFAULT_LAYOUT
    cur = invoice.get("currency") or "NGN"
    flags = client_flags(client)
    snapshot = invoice.get("bankAccountSnapshot") or {}
    proforma = bool(invoice.get("isProforma"))

    doc = Doc("portrait", "a4")
    y = max(15 + 30, 45)
    doc.set_font("times", "bold")
    doc.set_font_size(14)
    doc.text("PRO FORMA INVOICE" if proforma else "INVOICE", PAGE_WIDTH / 2, y, "center")
    y += 10

    top = y
    y = _bill_to(doc, client, y, invoice.get("contractNo"), invoice.get("rigWellName"), flags)
    right_x, ry = _meta_top(doc, invoice, top)

    if invoice.get("invoiceType") in ("PO", "NON_PO"):
        if invoice.get("seNumber"):
            _labelled(doc, "Service Entry", invoice.get("seNumber"), right_x, ry)
            ry += 5
        is_po = invoice.get("invoiceType") == "PO"
        value = invoice.get("poNumber") if is_po else invoice.get("nonPoRefNo")
        _labelled(doc, _ref_label(flags, is_po), "NON PO" if value is None else value, right_x, ry)
    ry += 5

    if invoice.get("seNumber") or invoice.get("rigWellName"):
        if flags["seBeside"] and invoice.get("invoiceType") == "PO":
            _labelled(doc, "SE:", invoice.get("seNumber"), right_x, ry)
        elif not flags["seBeside"] and not flags["wellInBillTo"] and flags["rigLabel"]:
            _labelled(doc, flags["rigLabel"], invoice.get("rigWellName"), right_x, ry)

    y = max(y + (15 if flags["wellInBillTo"] else 10), ry + 8)

    if flags["showPeriod"]:
        doc.set_font("helvetica", "bold")
        doc.set_font_size(10)
        doc.text(f"PERIOD: {invoice.get('period') or ''}", PAGE_WIDTH - MARGIN_X, y, "right")
        y += 6

    body = invoice_table(invoice)

    y = auto_table(
        doc,
        start_y=y,
        margin=table_margin(doc, layout),
        head=[["S/N", "Description", "Qty", f"Rate ({cur})", f"Amount ({cur})"]],
        body=body,
        styles={"font": "helvetica", "fontSize": 9, "cellPadding": 1.5, "lineWidth": 0.2},
        head_styles={"fillColor": (255, 255, 255), "fontStyle": "bold", "halign": "center"},
        column_styles={
            0: {"cellWidth": 12, "halign": "center"},
            1: {"cellWidth": "auto"},
            2: {"cellWidth": 16, "halign": "center"},
            3: {"cellWidth": 28, "halign": "right"},
            4: {"cellWidth": 30, "halign": "right"},
        },
    ) + 10

    if proforma:  # no bank details on a pro forma
        doc.set_font("helvetica", "italic")
        doc.set_font_size(9)
        doc.text("This is a pro forma invoice and is not a demand for payment.", MARGIN_X, y)
        y += 6
    else:
        y = _bank_block(doc, snapshot, y, layout)

    # signature block: gap, "For: ...", signature, name, position = about 30 mm
    y = ensure_space(doc, y, 30, layout)
    y += 8
    doc.set_font("helvetica", "bold")
    doc.set_font_size(10)
    doc.text("For: Uniterm Nigeria Limited", MARGIN_X, y)
    draw_prepared_by(doc, invoice, MARGIN_X, y, font="helvetica", font_size=10, users=users, signature_bytes=signature_bytes)

    decorate_pages(doc, layout)
    return doc.output()


# ---------------------------------------------------------------- location invoice

CATERING_LABELS = {
    "EXTRA_BREAKFAST": "Extra breakfast",
    "EXTRA_LUNCH_DINNER": "Extra lunch / dinner",
    "FULL_ACCOMMODATION": "Full accommodation",
    "ACCOMMODATION_WITHOUT_FOOD": "Accommodation without food",
}


def location_table(invoice):
    """Body rows of a location invoice's table (shared by the PDF and the Word copy)."""
    snapshot = invoice.get("bankAccountSnapshot") or {}
    is_ngn = snapshot.get("currency") == "NGN"
    curr = "NGN" if is_ngn else "USD"
    right = {"halign": "right"}
    body = []
    if invoice.get("kind") == "RIG_RATE":
        body.append(["", C(f"{invoice.get('locationName')} RIG RATE FOR {invoice.get('period')}".upper(), colSpan=4, fontStyle="bold")])
        for i, line in enumerate(invoice.get("rateLines") or []):
            if not line.get("hoursWorked"):
                desc = (line.get("rateName") or "").upper()
            else:
                desc = (
                    f"Uniterm {js_num(line.get('companySharePercent'))}% Day Rate "
                    f"({js_num(line.get('days'))}) {line.get('rateName')}"
                )
            body.append(
                [
                    str(i + 1),
                    desc,
                    fmt4(line.get("billableDays")),
                    C(fmt4(line.get("dailyRate")), **right),
                    C(fmt4(line.get("amount")), **right),
                ]
            )
    else:
        body.append(
            [
                "",
                C(f"PROVISION OF CATERING SERVCIES FOR {invoice.get('locationName')} {invoice.get('period')}".upper(), colSpan=4, fontStyle="bold"),
            ]
        )
        for i, line in enumerate(invoice.get("cateringLines") or []):
            body.append(
                [
                    str(i + 1),
                    CATERING_LABELS.get(line.get("category"), line.get("category")),
                    js_num(line.get("quantity")),
                    C(fmt4(line.get("unitPrice")), **right),
                    C(fmt4(line.get("amount")), **right),
                ]
            )

    bold_r = {"fontStyle": "bold", "halign": "right"}
    body.append(["", C("Sub-Total", fontStyle="bold"), "", "", C(fmt4(invoice.get("subTotal")), **bold_r)])
    split = invoice.get("splitPercent")
    if split and Decimal(str(split)) != 100:
        body.append(["", C(f"{js_num(split)}% Split ({curr})", fontStyle="bold"), "", "", C(fmt4(invoice.get("splitAmount")), **bold_r)])
    body.append(["", C(vat_line_label(invoice), fontStyle="bold"), "", "", C(fmt4(invoice.get("vat")), **bold_r)])
    words = spell_currency(invoice.get("total"), "Naira" if is_ngn else "Dollars", "Kobo" if is_ngn else "Cents")
    body.append(
        [
            C(words, colSpan=3, fontStyle="bold", valign="middle"),
            C("Total", halign="center", fontStyle="bold"),
            C(fmt4(invoice.get("total")), **bold_r),
        ]
    )

    return body


def location_invoice_pdf(invoice, client, users=(), signature_bytes=None) -> bytes:
    layout = DEFAULT_LAYOUT
    snapshot = invoice.get("bankAccountSnapshot") or {}
    is_ngn = snapshot.get("currency") == "NGN"
    curr = "NGN" if is_ngn else "USD"
    flags = client_flags(client)
    po_number = invoice.get("poNumber")
    se_number = invoice.get("seNumber")
    is_po = bool(po_number)

    doc = Doc("portrait", "a4")
    y = max(15 + 30, 45)
    doc.set_font("times", "bold")
    doc.set_font_size(14)
    doc.text("INVOICE", PAGE_WIDTH / 2, y, "center")
    y += 10

    top = y
    y = _bill_to(doc, client, y, invoice.get("contractNo"), invoice.get("locationName"), flags)
    right_x, ry = _meta_top(doc, invoice, top)

    if se_number:
        _labelled(doc, "Service Entry", se_number, right_x, ry)
        ry += 5
    _labelled(doc, _ref_label(flags, is_po), po_number if is_po else (invoice.get("nonPoRefNo") or "NON PO"), right_x, ry)
    ry += 5

    if se_number or invoice.get("locationName"):
        if flags["seBeside"] and is_po:
            _labelled(doc, "SE:", se_number, right_x, ry)
        elif not flags["seBeside"] and not flags["wellInBillTo"] and flags["rigLabel"]:
            # location invoices name the location; a client's own label (e.g. "Vessel:") wins
            label = "Location Name:" if flags["rigLabel"] == "Rig/Well Name:" else flags["rigLabel"]
            _labelled(doc, label, invoice.get("locationName"), right_x, ry)

    y = max(y + (15 if flags["wellInBillTo"] else 10), ry + 8)

    if flags["showPeriod"]:
        doc.set_font("helvetica", "bold")
        doc.set_font_size(10)
        doc.text(f"PERIOD: {invoice.get('period') or ''}", PAGE_WIDTH - MARGIN_X, y, "right")
        y += 6

    body = location_table(invoice)

    y = auto_table(
        doc,
        start_y=y,
        margin=table_margin(doc, layout),
        head=[["S/N", "Description", "Qty", f"Rate ({curr})", f"Amount ({curr})"]],
        body=body,
        styles={"font": "times", "fontSize": 9, "cellPadding": 1.5, "lineWidth": 0.2},
        head_styles={"fillColor": (255, 255, 255), "fontStyle": "bold", "halign": "center"},
        column_styles={
            0: {"cellWidth": 12, "halign": "center"},
            1: {"cellWidth": "auto"},
            2: {"cellWidth": 16, "halign": "center"},
            3: {"cellWidth": 32, "halign": "right"},
            4: {"cellWidth": 35, "halign": "right"},
        },
    ) + 10

    y = _bank_block(doc, snapshot, y, layout)
    y = ensure_space(doc, y, 40, layout)
    doc.set_font("times", "bold")
    doc.text("For: Uniterm Nigeria Limited", MARGIN_X, y)
    draw_prepared_by(doc, invoice, MARGIN_X, y, font="times", users=users, signature_bytes=signature_bytes)

    decorate_pages(doc, layout)
    return doc.output()


# ---------------------------------------------------------------- file names (same as the frontend)


def invoice_file_name(invoice):
    first = ((invoice.get("lineItems") or [{}])[0] or {}).get("description")
    label = (invoice.get("description") or first or "PACKAGE").upper()
    return safe_file_name(f"{invoice.get('invoiceNumber')}-{label}.pdf")


def location_invoice_file_name(invoice):
    return safe_file_name(
        f"{invoice.get('invoiceNumber')}-{invoice.get('locationName')} {invoice.get('kind')} FOR {invoice.get('period')}.pdf"
    )


def safe_file_name(name):
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "-")
    return name
