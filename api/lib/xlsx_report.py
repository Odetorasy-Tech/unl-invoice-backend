"""Plain Excel exports for the tracking lists."""
from django.utils import timezone
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def build_report(title: str, columns, rows, money_keys=()):
    """columns: [(key, header, width)]"""
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append([f"{title} - generated {timezone.localtime():%d %b %Y %H:%M}"])
    ws["A1"].font = Font(bold=True, size=12)
    ws.append([])
    ws.append([h for _, h, _ in columns])
    for i, (_, _, width) in enumerate(columns, start=1):
        cell = ws.cell(row=3, column=i)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3864")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = width
    for r in rows:
        ws.append([r.get(k) for k, _, _ in columns])
    for i, (key, _, _) in enumerate(columns, start=1):
        if key in money_keys:
            for row in ws.iter_rows(min_row=4, min_col=i, max_col=i):
                row[0].number_format = "#,##0.00"
    ws.freeze_panes = "A4"
    if rows:
        ws.auto_filter.ref = f"A3:{get_column_letter(len(columns))}{3 + len(rows)}"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _write_sheet(ws, title, columns, rows, money_keys):
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=12)
    ws.append([])
    ws.append([h for _, h, _ in columns])
    for i, (_, _, width) in enumerate(columns, start=1):
        cell = ws.cell(row=3, column=i)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3864")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = width
    for r in rows:
        ws.append([r.get(k) for k, _, _ in columns])
        if r.get("_bold"):
            for cell in ws[ws.max_row]:
                cell.font = Font(bold=True)
    for i, (key, _, _) in enumerate(columns, start=1):
        if key in money_keys:
            for row in ws.iter_rows(min_row=4, min_col=i, max_col=i):
                row[0].number_format = "#,##0.00"
    ws.freeze_panes = "A4"
    if rows:
        ws.auto_filter.ref = f"A3:{get_column_letter(len(columns))}{3 + len(rows)}"


def build_workbook(sheets):
    """sheets: [(sheet_name, title, columns, rows, money_keys)]"""
    wb = Workbook()
    wb.remove(wb.active)
    for name, title, columns, rows, money_keys in sheets:
        _write_sheet(wb.create_sheet(name[:31]), title, columns, rows, money_keys)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
