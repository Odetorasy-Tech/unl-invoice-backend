"""
Excel reports, all with one look (the same design system as the app and the PDF reports).

Every report sheet reads top to bottom in order of importance:
  1. a hero band: the dashboard's hexagon field with the logo, the title (last word in the serif accent) and
     when it was made; the title is also the A1 cell value, so it still reads with pictures switched off;
  2. key figures: totals per currency for the main amount column (overdue in red, money in in teal);
  3. the table: dark header with an orange rule, zebra rows, totals in bold with a rule above.

Working aids: the band, figures and header stay in view while scrolling (freeze panes), filters on the
header, header hints (input messages), conditional colour (red when late, data bars on the main amount),
links where a row has one, print set to fit the width with the header repeated and "Page x of y".

Signatures are unchanged: build_report(title, columns, rows, money_keys) and
build_workbook([(sheet_name, title, columns, rows, money_keys)]). columns: [(key, header, width)].
Row extras: "_bold": True for a total row, "_link": URL for the first column.
"""
import io
from collections import defaultdict
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.formatting.rule import CellIsRule, DataBarRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

# ---------------------------------------------------------------- tokens (match api/reports/kit.py)
INK = "1C1712"
MUTED = "6F655B"
RULE = "E6DDD0"
WASH = "FAF6F0"
ZEBRA = "FCFAF7"
BAND = "16120E"
BRAND = "E8851A"
BRAND_INK = "A8520A"
TEAL = "1A7A70"
TEAL_WASH = "E9F4F2"
RED = "B42318"
FONT = "Calibri"

AGEING = {"Not due": "2E9C8F", "1-30 days": "F2B266", "31-60 days": "E8851A", "61-90 days": "C25B12",
          "Over 90 days": "B42318", "No due date": "C9BFB2"}
MONEY_IN = {"received", "paid", "amountPaid", "net", "netReceived", "amountReceived"}
LATE = {"daysOverdue", "Over 90 days"}
MAIN_AMOUNT = ("outstanding", "net", "total", "amount", "gross", "amountDue")
CURRENCY_FMT = {"NGN": '"₦"#,##0.00', "USD": '"$"#,##0.00'}
MONEY_FMT = '#,##0.00;[Red]-#,##0.00;"–"'
HINTS = {
    "currency": "NGN or USD. Amounts on the row are in this currency.",
    "daysOverdue": "Days past the due date. Red when late.",
    "aging": "How long the document has been due.",
    "outstanding": "Amount still to be paid.",
    "received": "Amount paid so far.",
    "net": "Amount that reached the bank after deductions.",
    "totalDeductions": "VAT, WHT, NCD and other deductions together.",
}

HERE = Path(__file__).resolve().parent.parent
HERO = HERE / "reports" / "assets" / "report-hero-sheet.jpg"
LOGO = HERE / "pdf" / "unl-logo.png"
FONTS = HERE / "pdf" / "fonts"

BAND_ROW, KPI_LABEL_ROW, KPI_VALUE_ROW, HEAD_ROW = 1, 3, 4, 6
BAND_PX = 104

thin = Side(style="thin", color=RULE)
ink_rule = Side(style="medium", color=INK)
brand_rule = Side(style="medium", color=BRAND)


def _fill(hex_):
    return PatternFill("solid", fgColor=hex_)


def _px(width) -> int:
    return int((width or 10) * 7 + 5)


def _split_title(title: str):
    """
    'Statement of overdue invoices - Acme' -> ('Statement of overdue', 'invoices', 'Acme');
    'Weekly invoice report, 21 Dec - 27 Dec 2026' -> ('Weekly invoice', 'report', '21 Dec - 27 Dec 2026').
    The accent (serif italic) is the last word when it is a plain lower-case word.
    """
    main, _, sub = title.partition(" - ")
    if ", " in main:
        main, _, before = main.partition(", ")
        sub = f"{before} - {sub}" if sub else before
    words = main.split()
    if len(words) >= 2 and words[-1].isalpha() and words[-1].islower():
        return " ".join(words[:-1]), words[-1], sub
    return main, "", sub


@lru_cache(maxsize=32)
def _band_png(title: str, accent: str, subtitle: str, stamp: str, width_px: int) -> bytes | None:
    """The hero band as a picture, drawn at 2x for sharp screens."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:  # pragma: no cover - Pillow ships with the app
        return None
    s = 2
    w, h = max(480, width_px) * s, BAND_PX * s
    band = Image.new("RGB", (w, h), "#" + BAND)
    if HERO.exists():
        hero = Image.open(HERO).convert("RGB")
        scale = h / hero.height
        hero = hero.resize((max(w, int(hero.width * scale)), h))
        band.paste(hero.crop((hero.width - w, 0, hero.width, h)), (0, 0))
    draw = ImageDraw.Draw(band)
    x = 20 * s
    if LOGO.exists():
        logo = Image.open(LOGO).convert("RGBA")
        lh = 22 * s
        logo = logo.resize((int(logo.width * lh / logo.height), lh))
        band.paste(logo, (x, 14 * s), logo)
    try:
        bold = ImageFont.truetype(str(FONTS / "Inter-700.ttf"), 26 * s)
        serif = ImageFont.truetype(str(FONTS / "InstrumentSerif-Italic.ttf"), 31 * s)
        small = ImageFont.truetype(str(FONTS / "Inter-400.ttf"), 11 * s)
        small_b = ImageFont.truetype(str(FONTS / "Inter-600.ttf"), 11 * s)
    except OSError:
        bold = serif = small = small_b = ImageFont.load_default()
    base = 74 * s
    draw.text((x, base), title, font=bold, fill="#F6EFE4", anchor="ls")
    if accent:
        tx = x + draw.textlength(title + " ", font=bold)
        draw.text((tx, base + 1 * s), accent, font=serif, fill="#" + BRAND, anchor="ls")
    if subtitle:
        draw.text((x, base + 18 * s), subtitle, font=small_b, fill="#D8CDBE", anchor="ls")
    draw.text((w - 20 * s, base + 18 * s), stamp, font=small, fill="#B9AE9F", anchor="rs")
    draw.rectangle((0, h - 2 * s, w, h), fill="#" + BRAND)
    out = io.BytesIO()
    band.save(out, "JPEG", quality=86, optimize=True)
    return out.getvalue()


def _value(v):
    if isinstance(v, str) and len(v) == 10 and v[4] == "-" and v[7] == "-":
        try:
            return date.fromisoformat(v)  # "2026-12-20" -> a real date, so it sorts and filters as one
        except ValueError:
            return v
    if isinstance(v, datetime):
        return timezone.localtime(v).replace(tzinfo=None) if timezone.is_aware(v) else v
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)
    if isinstance(v, dict):
        return None
    return v


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _kpis(columns, rows, money_keys):
    """Key figures for the top of the sheet, worked out from the rows (total rows left out)."""
    keys = [k for k, _, _ in columns]
    head = {k: h for k, h, _ in columns}
    data = [r for r in rows if not r.get("_bold") and not r.get("_group")]
    out = [{"label": "Rows", "value": len(data), "fmt": "#,##0"}]
    money = [k for k in keys if k in money_keys]
    if not money:
        return out
    main = next((k for k in MAIN_AMOUNT if k in money), money[-1])
    if "currency" in keys:
        by = defaultdict(float)
        late = defaultdict(float)
        for r in data:
            cur = r.get("currency") or "–"
            by[cur] += _num(r.get(main))
            if "daysOverdue" in keys and _num(r.get("daysOverdue")) > 0:
                late[cur] += _num(r.get(main))
        for cur in sorted(by)[:3]:
            out.append({"label": f"{head[main]} · {cur}", "value": round(by[cur], 2),
                        "fmt": CURRENCY_FMT.get(cur, MONEY_FMT), "tone": "in" if main in MONEY_IN else None})
            if "daysOverdue" in keys:
                out.append({"label": f"Overdue · {cur}", "value": round(late[cur], 2),
                            "fmt": CURRENCY_FMT.get(cur, MONEY_FMT), "tone": "warn" if late[cur] else None})
    else:
        for k in ([main] + [m for m in money if m != main])[:3]:
            cur = "USD" if k.lower().endswith("usd") else "NGN" if k.lower().endswith("ngn") else ""
            out.append({"label": head[k], "value": round(sum(_num(r.get(k)) for r in data), 2),
                        "fmt": CURRENCY_FMT.get(cur, MONEY_FMT), "tone": "in" if k in MONEY_IN else None})
    return out[:6]


def _write_sheet(ws, title, columns, rows, money_keys):
    n = len(columns)
    last = get_column_letter(n)
    money_keys = set(money_keys or ())
    stamp = f"Generated {timezone.localtime():%d %b %Y, %H:%M}"
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = BRAND

    for i, (_, _, width) in enumerate(columns, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width

    # 1. hero band
    lead, accent, sub = _split_title(title)
    ws.row_dimensions[BAND_ROW].height = BAND_PX * 0.75
    ws.merge_cells(f"A{BAND_ROW}:{last}{BAND_ROW}")
    cell = ws.cell(BAND_ROW, 1, f"{title} · {stamp}")
    cell.font = Font(name=FONT, bold=True, size=18, color="F6EFE4")
    cell.fill = _fill(BAND)
    cell.alignment = Alignment(vertical="bottom", indent=1)
    width_px = sum(_px(w) for _, _, w in columns)
    png = _band_png(lead, accent, sub, stamp, width_px)
    if png:
        img = XLImage(io.BytesIO(png))
        img.width, img.height = max(480, width_px), BAND_PX
        ws.add_image(img, "A1")
    ws.row_dimensions[2].height = 8

    # 2. key figures, spread across the columns
    kpis = _kpis(columns, rows, money_keys)
    k = min(len(kpis), n)
    groups, start = [], 1
    for i in range(k):
        size = n // k + (1 if i < n % k else 0)
        groups.append((start, start + size - 1))
        start += size
    ws.row_dimensions[KPI_LABEL_ROW].height = 18
    ws.row_dimensions[KPI_VALUE_ROW].height = 30
    for (a, b), kpi in zip(groups, kpis):
        tone = kpi.get("tone")
        bg = TEAL_WASH if tone == "in" else WASH
        for row in (KPI_LABEL_ROW, KPI_VALUE_ROW):
            for c in range(a, b + 1):
                ws.cell(row, c).fill = _fill(bg)
            ws.cell(row, a).border = Border(left=Side(style="thick", color=TEAL if tone == "in" else RED if tone == "warn" else BRAND))
            if b > a:
                ws.merge_cells(start_row=row, start_column=a, end_row=row, end_column=b)
        lc = ws.cell(KPI_LABEL_ROW, a, kpi["label"].upper())
        lc.font = Font(name=FONT, size=8, bold=True, color=TEAL if tone == "in" else MUTED)
        lc.alignment = Alignment(vertical="bottom", indent=1)
        vc = ws.cell(KPI_VALUE_ROW, a, kpi["value"])
        vc.number_format = kpi["fmt"]
        vc.font = Font(name=FONT, size=16, bold=True, color=TEAL if tone == "in" else RED if tone == "warn" else INK)
        vc.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[5].height = 12

    # 3. the table
    ws.row_dimensions[HEAD_ROW].height = 30
    for i, (key, header, _) in enumerate(columns, start=1):
        c = ws.cell(HEAD_ROW, i, header)
        colour = AGEING.get(key)
        c.fill = _fill(colour or INK)
        c.font = Font(name=FONT, bold=True, size=10, color=INK if colour in ("F2B266", "C9BFB2") else "FFFFFF")
        c.alignment = Alignment(vertical="center", wrap_text=True, indent=0 if key in money_keys else 1,
                                horizontal="right" if key in money_keys else "left")
        c.border = Border(bottom=brand_rule)
        if key in HINTS:
            dv = DataValidation(type=None, allow_blank=True, showInputMessage=True, showErrorMessage=False,
                                promptTitle=header[:32], prompt=HINTS[key][:255])
            dv.add(c.coordinate)
            ws.add_data_validation(dv)

    first = HEAD_ROW + 1
    for j, r in enumerate(rows):
        rn = first + j
        if r.get("_group"):  # a heading row across the table: the document the rows below belong to
            ws.merge_cells(start_row=rn, start_column=1, end_row=rn, end_column=n)
            c = ws.cell(rn, 1, str(r["_group"]))
            c.font = Font(name=FONT, bold=True, size=11, color=INK)
            c.fill = _fill(WASH)
            c.alignment = Alignment(vertical="center", indent=1)
            c.border = Border(top=ink_rule, bottom=thin)
            ws.row_dimensions[rn].height = 22
            continue
        total = bool(r.get("_bold"))
        for i, (key, _, _) in enumerate(columns, start=1):
            c = ws.cell(rn, i, _value(r.get(key)))
            is_money = key in money_keys
            if is_money:
                c.number_format = MONEY_FMT
            elif isinstance(c.value, (date, datetime)):
                c.number_format = "dd mmm yyyy"
            c.alignment = Alignment(vertical="center", horizontal="right" if is_money else None,
                                    indent=0 if is_money else 1)
            if r.get("_head"):  # a bold heading row inside the table
                c.font = Font(name=FONT, bold=True, size=10, color=INK)
                c.fill = _fill(WASH)
                c.border = Border(top=Side(style="thick", color=INK) if r.get("_rule") else thin, bottom=thin)
            elif total:
                c.font = Font(name=FONT, bold=True, size=10, color=INK)
                c.fill = _fill(WASH)
                c.border = Border(top=ink_rule, bottom=thin)
            else:
                c.font = Font(name=FONT, size=10, color=TEAL if key in MONEY_IN else INK, bold=i == 1)
                c.border = Border(bottom=thin)
                if j % 2 == 1:
                    c.fill = _fill(ZEBRA)
        if r.get("_link") and not total:
            c = ws.cell(rn, 1)
            c.hyperlink = r["_link"]
            c.font = Font(name=FONT, size=10, bold=True, color=BRAND_INK, underline="single")
        ws.row_dimensions[rn].height = 18
    if not rows:
        c = ws.cell(first, 1, "Nothing to show for this period.")
        c.font = Font(name=FONT, size=10, italic=True, color=MUTED)
        c.alignment = Alignment(indent=1)
    end = first + max(len(rows), 1) - 1

    keys = [k for k, _, _ in columns]
    if rows:
        for key in LATE & set(keys):
            col = get_column_letter(keys.index(key) + 1)
            ws.conditional_formatting.add(f"{col}{first}:{col}{end}", CellIsRule(
                operator="greaterThan", formula=["0"], font=Font(name=FONT, color=RED, bold=True)))
        main = next((k for k in MAIN_AMOUNT if k in keys and k in money_keys), None)
        data_rows = [r for r in rows if not r.get("_bold") and not r.get("_group")]
        if main and len(data_rows) > 1:
            col = get_column_letter(keys.index(main) + 1)
            ws.conditional_formatting.add(f"{col}{first}:{col}{first + len(data_rows) - 1}", DataBarRule(
                start_type="num", start_value=0, end_type="max", color="F4C08A", showValue=True))
        ws.auto_filter.ref = f"A{HEAD_ROW}:{last}{end}"

    # stay in view while scrolling: band, figures and header
    ws.freeze_panes = f"A{first}"

    # print: fit the width, repeat the header, page x of y
    ws.print_title_rows = f"{HEAD_ROW}:{HEAD_ROW}"
    ws.page_setup.orientation = "landscape" if sum(w for _, _, w in columns) > 110 else "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.6
    ws.oddFooter.left.text = title.replace("&", "&&")
    ws.oddFooter.left.size = 8
    ws.oddFooter.right.text = "Page &P of &N"
    ws.oddFooter.right.size = 8


def _book():
    wb = Workbook()
    wb.properties.creator = "Uniterm Invoice"
    try:
        from api.lib.business import company_profile

        wb.properties.company = company_profile().get("legalName", "")
    except Exception:  # noqa: BLE001 - settings unreadable: leave the field empty
        pass
    return wb


def _save(wb) -> bytes:
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def build_report(title: str, columns, rows, money_keys=()):
    """columns: [(key, header, width)]"""
    wb = _book()
    ws = wb.active
    ws.title = (title.split(" - ")[0] or "Report")[:31]
    wb.properties.title = title
    _write_sheet(ws, title, columns, rows, money_keys)
    return _save(wb)


def build_workbook(sheets):
    """sheets: [(sheet_name, title, columns, rows, money_keys)]"""
    wb = _book()
    wb.remove(wb.active)
    for name, title, columns, rows, money_keys in sheets:
        _write_sheet(wb.create_sheet(name[:31]), title, columns, rows, money_keys)
    if sheets:
        wb.properties.title = sheets[0][1]
    return _save(wb)
