"""
Fills the SAP ByD "New Sales Order" upload workbook (one sales order per
file, as the Excel add-in expects). Pure function, no database access.

The template (so_template.xlsx) is a slimmed copy of a real upload file;
see scripts/build_sap_template.py. Only the cell values change - the XML
maps, mapped tables and hidden sheets the add-in relies on are untouched.
We edit the XML directly because openpyxl drops XML maps on save.
"""
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

TEMPLATE = Path(__file__).with_name("so_template.xlsx")
FIRST_ITEM_ROW = 16
EXCEL_EPOCH = datetime(1899, 12, 30)


@dataclass
class SoItem:
    product_id: str
    quantity: int = 1
    ship_from: str = "UN1000"
    item_type: str = "Service - fixed price without actuals"
    amount: object = None  # Decimal net price of the line (direct sending only; the Excel template has no column)


@dataclass
class SalesOrder:
    account_id: str
    description: str
    external_reference: str  # the invoice number
    sales_unit: str
    posting_date: date
    currency: str
    items: list = field(default_factory=list)
    gross: bool = False
    attachments: list = field(default_factory=list)  # [(filename, pdf_bytes)] - direct sending only


def _excel_serial(dt: datetime) -> str:
    delta = dt - EXCEL_EPOCH
    return f"{delta.days + delta.seconds / 86400 + delta.microseconds / 86400e6:.10f}"


def _cell_re(ref):
    return re.compile(rf'<c r="{ref}"(?P<attrs>[^>]*?)(?:/>|>.*?</c>)', re.S)


def _style(xml, ref):
    m = _cell_re(ref).search(xml)
    s = re.search(r's="(\d+)"', m.group("attrs")) if m else None
    return f' s="{s.group(1)}"' if s else ""


def _str_cell(ref, value, style):
    return f'<c r="{ref}"{style} t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>'


def _num_cell(ref, value, style):
    return f'<c r="{ref}"{style}><v>{value}</v></c>'


def _set(xml, ref, maker, value):
    style = _style(xml, ref)
    new = maker(ref, value, style)
    pattern = _cell_re(ref)
    if pattern.search(xml):
        return pattern.sub(lambda _m: new, xml, count=1)
    raise ValueError(f"Template has no cell {ref}")


def _item_rows(xml, items):
    """Replace row 16 with one row per item (same height and styles)."""
    row_re = re.compile(rf'<row r="{FIRST_ITEM_ROW}"(?P<attrs>[^>]*)>(?P<body>.*?)</row>', re.S)
    m = row_re.search(xml)
    if not m:
        raise ValueError("Template has no item row")
    attrs, body = m.group("attrs"), m.group("body")
    styles = {col: _style(body, f"{col}{FIRST_ITEM_ROW}") for col in "BCDE"}
    rows = []
    for i, it in enumerate(items):
        r = FIRST_ITEM_ROW + i
        cells = (
            _str_cell(f"B{r}", it.product_id, styles["B"])
            + _num_cell(f"C{r}", it.quantity, styles["C"])
            + _str_cell(f"D{r}", it.ship_from, styles["D"])
            + _str_cell(f"E{r}", it.item_type, styles["E"])
        )
        rows.append(f'<row r="{r}"{attrs}>{cells}</row>')
    return row_re.sub(lambda _m: "".join(rows), xml, count=1)


def build_sales_order_file(so: SalesOrder, now: datetime | None = None, sender_id: str | None = None) -> bytes:
    if not so.items:
        raise ValueError("A sales order needs at least one item")
    now = now or datetime.now(ZoneInfo("Africa/Lagos")).replace(tzinfo=None)
    last_row = FIRST_ITEM_ROW + len(so.items) - 1

    out = BytesIO()
    with zipfile.ZipFile(TEMPLATE) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                x = data.decode()
                x = _set(x, "C2", _num_cell, _excel_serial(now))                    # Last Updated on
                x = _set(x, "I3", _str_cell, sender_id or str(uuid.uuid4()).upper())  # sender technical ID
                x = _set(x, "C5", _str_cell, so.account_id)                         # Account ID
                x = _set(x, "I5", _str_cell, now.strftime("%Y%m%d%H%M%S.") + f"{now.microsecond * 10:07d}")
                x = _set(x, "C7", _str_cell, so.description)
                x = _set(x, "C8", _str_cell, so.external_reference)
                x = _set(x, "C9", _str_cell, so.sales_unit)
                x = _set(x, "C11", _str_cell, so.posting_date.strftime("%Y-%m-%dT00:00:00Z"))
                x = _set(x, "C12", lambda r, v, s: f'<c r="{r}"{s} t="b"><v>{v}</v></c>', 1 if so.gross else 0)
                x = _set(x, "C13", _str_cell, so.currency)
                x = _item_rows(x, so.items)
                x = re.sub(r'<dimension ref="[^"]+"/>', f'<dimension ref="A1:I{max(last_row, 16)}"/>', x)
                data = x.encode()
            elif info.filename == "xl/tables/table1.xml":
                data = re.sub(rb'ref="B15:E\d+"', f'ref="B15:E{last_row}"'.encode(), data, count=1)
            elif info.filename == "xl/workbook.xml":
                data = re.sub(
                    rb"Data!\$B\$15:\$C\$\d+", f"Data!$B$15:$C${last_row}".encode(), data, count=1
                )
            zout.writestr(info, data)
    return out.getvalue()


def read_sales_order_file(data: bytes) -> dict:
    """
    Reads an upload file back - used to pick up the Sales Order ID that the
    SAP add-in writes into C4 after a successful upload (SaveBack).
    """
    from openpyxl import load_workbook

    ws = load_workbook(BytesIO(data), read_only=True, data_only=True)["Data"]
    values = {}
    for row in ws.iter_rows(min_row=1, max_row=13, min_col=2, max_col=3, values_only=True):
        if row[0]:
            values[str(row[0]).strip().rstrip(":* \n")] = row[1]
    return {
        "salesOrderId": (str(values.get("Sales Order ID") or "").strip() or None),
        "externalReference": (str(values.get("External Reference") or "").strip() or None),
        "accountId": values.get("Account ID"),
    }


# ---------------------------------------------------------------- SAP "Sales Orders" list export


def read_sales_order_list(data: bytes) -> list[dict] | None:
    """
    Reads SAP's sales order list export (Sales Orders > All Orders > Export to
    Excel). Returns one dict per row, or None if the file is not that list.
    Read straight from the XML: SAP leaves out cell addresses, which openpyxl rejects.
    """
    import xml.etree.ElementTree as ET
    import zipfile

    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    try:
        with zipfile.ZipFile(BytesIO(data)) as z:
            sheet = z.read("xl/worksheets/sheet1.xml")
    except (zipfile.BadZipFile, KeyError):
        return None
    rows = []
    for r in ET.fromstring(sheet).iter(ns + "row"):
        vals = []
        for c in r.findall(ns + "c"):
            t, v = c.find(f"{ns}is/{ns}t"), c.find(ns + "v")
            vals.append(((t.text if t is not None else v.text if v is not None else "") or "").strip())
        rows.append(vals)
    head = next((i for i, r in enumerate(rows) if "Sales Order ID" in r and "External Reference" in r), None)
    if head is None:
        return None
    cols = rows[head]
    out = []
    for r in rows[head + 1:]:
        row = dict(zip(cols, r))
        if row.get("Sales Order ID"):
            out.append(row)
    return out
