"""
Debit note PDF drawn on the server: the same page as the browser's (lib/generateDebitNotePdf.ts),
so a debit note can be downloaded or printed from the API too.

The bank box comes from Settings: the client's default account for the currency, else the first
active account in that currency (never typed into the code).
"""
from api.lib import banks
from api.lib.amount_words import spell_currency
from api.lib.business import company_profile
from api.models import BankAccount

from .invoices import draw_prepared_by, fmt, ordinal_date
from .jspdf import C, Doc, auto_table
from .letterhead import MARGIN_X, PAGE_WIDTH, PageLayout, decorate_pages, ensure_space, table_margin

DEBIT_NOTE_LAYOUT = PageLayout(top_y=42, bottom_y=264, footer_line_y=270, directors_y=273, revision_y=283)


def _wrap(doc: Doc, text: str, width: float) -> list[str]:
    lines, line = [], ""
    for word in str(text).split():
        test = f"{line} {word}".strip()
        if line and doc.text_width(test) > width:
            lines.append(line)
            line = word
        else:
            line = test
    return lines + ([line] if line else [])


def bank_rows(client_id, currency) -> tuple[str, list[tuple[str, str]]]:
    """(title, [(label, value)]) for the "Please pay to" box."""
    account = banks.client_default(client_id, currency) or (
        BankAccount.objects.filter(currency=currency, active=True).order_by("id").first())
    if not account:
        return "", []
    s = banks.snapshot(account)
    company = company_profile().get("legalName") or "Uniterm Nigeria Limited"
    short = company.split()[0]
    title = f"{short} {'Dollar' if currency == 'USD' else 'Naira'} Account Details"
    rows = [("Beneficiary Bank:", s.get("bankName")), ("Bank Address:", s.get("bankAddress")), ("Branch:", s.get("branch")),
            ("Sort Code:", s.get("sortCode")), ("Swift Code:", s.get("swiftCode")), ("ABA CODE:", s.get("abaNumber"))]
    if s.get("correspondentBankName"):
        rows += [("Correspondent Bank:", s.get("correspondentBankName")),
                 ("Bank Address:", s.get("correspondentBankAddress")),
                 ("Swift Code:", s.get("correspondentSwiftCode")),
                 ("Account Number:", s.get("correspondentAccountNumber")),
                 ("For Final Credit:", s.get("accountName")), ("Account Number:", s.get("accountNumber"))]
    else:
        rows += [("Account Name:", s.get("accountName")), ("Account Number:", s.get("accountNumber"))]
    return title, [(label, value) for label, value in rows if value]


def debit_note_pdf(dn: dict, client: dict, users=(), signature_bytes=None) -> bytes:
    """dn: the debit note as the API serialises it; client: {id, name, ...}."""
    layout = DEBIT_NOTE_LAYOUT
    company = company_profile()
    cur = dn.get("currency") or "NGN"
    doc = Doc("portrait", "a4")
    y = max(15 + 30, 45)

    doc.set_font("helvetica", "normal")
    doc.set_font_size(10)
    doc.text(ordinal_date(dn.get("date")) if dn.get("date") else "", MARGIN_X, y)
    y += 8
    doc.set_font("helvetica", "bold")
    doc.text(client.get("name") or dn.get("clientName") or "", MARGIN_X, y)
    y += 5
    attention = (company.get("attentionLine") or "").removesuffix(" Department")
    if attention:
        doc.text(attention, MARGIN_X, y)
    y += 10

    title = f"DEBIT NOTE: {dn.get('debitNoteNumber') or ''}"
    doc.set_font_size(13)
    doc.text(title, PAGE_WIDTH / 2, y, "center")
    y += 3
    w = doc.text_width(title)
    doc.set_line_width(0.3)
    doc.set_draw_color(0, 0, 0)
    doc.line(PAGE_WIDTH / 2 - w / 2, y + 1, PAGE_WIDTH / 2 + w / 2, y + 1)
    y += 8

    amount = float(dn.get("amount") or 0)
    y = auto_table(
        doc, start_y=y, margin=table_margin(doc, layout),
        head=[["Item", "Description", f"Amount\n({cur})"]],
        body=[["1", dn.get("description") or "", fmt(amount)], ["", "Total", fmt(amount)]],
        styles={"font": "helvetica", "fontSize": 10, "cellPadding": 3, "lineWidth": 0.2},
        head_styles={"fillColor": (255, 255, 255), "fontStyle": "bold", "halign": "center"},
        column_styles={0: {"cellWidth": 15, "halign": "center"}, 1: {"cellWidth": "auto"},
                       2: {"cellWidth": 35, "halign": "right", "fontStyle": "bold"}},
    ) + 8

    doc.set_font("helvetica", "bold")
    doc.set_font_size(10)
    words = spell_currency(amount, "Naira" if cur == "NGN" else "Dollars", "Kobo" if cur == "NGN" else "Cents", prefix=False)
    words = words.rstrip(". ")
    label = f"{'Amount in Word: ' if cur == 'NGN' else ''}{words if words.lower().endswith('only') else words + ' Only'}."
    wrapped = _wrap(doc, label, PAGE_WIDTH - MARGIN_X * 2)
    y = ensure_space(doc, y, len(wrapped) * 5 + 8, layout)
    for i, line in enumerate(wrapped):
        doc.text(line, PAGE_WIDTH / 2, y + i * 5, "center")
    y += len(wrapped) * 5 + 8

    title, rows = bank_rows(client.get("id"), cur)
    if rows:
        y = ensure_space(doc, y, 4 + 8 + len(rows) * 6.5, layout)
        doc.set_font("helvetica", "normal")
        doc.set_font_size(10)
        doc.text("Please pay to:", MARGIN_X, y)
        y += 4
        y = auto_table(
            doc, start_y=y, margin=table_margin(doc, layout, 60),
            head=[[C(title, colSpan=2, halign="center")]],
            body=[[a, b] for a, b in rows],
            styles={"font": "helvetica", "fontSize": 9.5, "cellPadding": 1.8, "lineWidth": 0.2},
            head_styles={"fillColor": (255, 255, 255), "fontStyle": "bold"},
            column_styles={0: {"cellWidth": 42, "fontStyle": "bold"}, 1: {"cellWidth": "auto"}},
        ) + 10

    y = ensure_space(doc, y, 60, layout)
    doc.set_font("helvetica", "bold")
    doc.set_font_size(10)
    doc.text("All debit notes are for immediate payment.", PAGE_WIDTH / 2, y, "center")
    y += 12
    doc.set_font("helvetica", "normal")
    doc.text("Yours truly,", MARGIN_X, y)
    y += 5
    doc.set_font("helvetica", "bold")
    doc.text(f"For {company.get('legalName') or 'Uniterm Nigeria Limited'}:", MARGIN_X, y)
    draw_prepared_by(doc, dn, MARGIN_X, y, font="helvetica", font_size=10, gap=15, users=users,
                     signature_bytes=signature_bytes)

    decorate_pages(doc, layout)
    return doc.output()


def debit_note_file_name(dn: dict) -> str:
    return f"Debit_Note_{dn.get('debitNoteNumber') or dn.get('id')}.pdf"
