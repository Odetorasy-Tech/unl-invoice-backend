"""
A small jsPDF-style drawing layer on top of ReportLab, so the frontend's
PDF generators (jsPDF + jspdf-autotable) can be ported line for line and
the server-made PDFs look the same as the ones the browser made.

Coordinates are millimetres from the TOP-left, like jsPDF. Drawing is
recorded per page and rendered at the end, so letterhead/footer can be
stamped on every page afterwards (jsPDF's setPage loop).
"""
import io
import logging
from pathlib import Path

from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas

log = logging.getLogger(__name__)

MM = 72 / 25.4  # points per mm
LINE_HEIGHT_FACTOR = 1.15  # jsPDF default

PAGE_SIZES = {"a4": (210.0, 297.0), "letter": (215.9, 279.4)}

# Fonts are EMBEDDED, so the PDF can be edited in Acrobat and other editors on any computer.
# Liberation Sans / Serif have exactly the same letter widths as Arial / Times New Roman
# (Helvetica / Times), so the layout does not move. Licence: SIL OFL, see fonts/LICENSE-liberation.txt.
FONT_DIR = Path(__file__).resolve().parent / "fonts"
EMBEDDED = {
    ("helvetica", "normal"): "LiberationSans-Regular",
    ("helvetica", "bold"): "LiberationSans-Bold",
    ("helvetica", "italic"): "LiberationSans-Italic",
    ("helvetica", "bolditalic"): "LiberationSans-BoldItalic",
    ("times", "normal"): "LiberationSerif-Regular",
    ("times", "bold"): "LiberationSerif-Bold",
    ("times", "italic"): "LiberationSerif-Italic",
    ("times", "bolditalic"): "LiberationSerif-BoldItalic",
}

FONTS = {
    ("helvetica", "normal"): "Helvetica",
    ("helvetica", "bold"): "Helvetica-Bold",
    ("helvetica", "italic"): "Helvetica-Oblique",
    ("helvetica", "bolditalic"): "Helvetica-BoldOblique",
    ("times", "normal"): "Times-Roman",
    ("times", "bold"): "Times-Bold",
    ("times", "italic"): "Times-Italic",
    ("times", "bolditalic"): "Times-BoldItalic",
}


def _register_fonts():
    """Swaps the built-in (not embedded) fonts for embedded ones. Falls back to the built-in ones if a file is missing."""
    try:
        for key, name in EMBEDDED.items():
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / f"{name}.ttf")))
            FONTS[key] = name
    except Exception as exc:  # noqa: BLE001 - a PDF with built-in fonts beats no PDF
        log.warning("embedded fonts not loaded: %s", exc)


_register_fonts()
DEFAULT_FONT = FONTS[("helvetica", "normal")]


def _rgb(c):
    if c is None:
        return None
    if isinstance(c, (int, float)):
        return (c / 255, c / 255, c / 255)
    return tuple(v / 255 for v in c)


class Doc:
    def __init__(self, orientation="portrait", fmt="a4"):
        w, h = PAGE_SIZES[fmt]
        self.width, self.height = (h, w) if orientation == "landscape" else (w, h)
        self.pages = [[]]
        self.page = 0
        self.family, self.style, self.size = "helvetica", "normal", 16
        self.text_color = (0, 0, 0)
        self.fill_color = (0, 0, 0)
        self.draw_color = (0, 0, 0)
        self.line_width = 0.2
        self.last_table_final_y = None

    # ------------------------------------------------------------ state
    def set_font(self, family, style=None):
        self.family = family
        if style is not None:
            self.style = style

    def set_font_size(self, size):
        self.size = size

    def set_text_color(self, r, g=None, b=None):
        self.text_color = _rgb((r, g, b) if g is not None else r)

    def set_fill_color(self, r, g=None, b=None):
        self.fill_color = _rgb((r, g, b) if g is not None else r)

    def set_draw_color(self, r, g=None, b=None):
        self.draw_color = _rgb((r, g, b) if g is not None else r)

    def set_line_width(self, w):
        self.line_width = w

    @property
    def font_name(self):
        return FONTS.get((self.family, self.style), DEFAULT_FONT)

    def text_width(self, s, font=None, size=None):
        return stringWidth(str(s), font or self.font_name, size or self.size) / MM

    # ------------------------------------------------------------ pages
    def add_page(self):
        self.pages.append([])
        self.page = len(self.pages) - 1

    def page_count(self):
        return len(self.pages)

    def set_page(self, n):  # 1-based like jsPDF
        self.page = n - 1

    def _op(self, *op):
        self.pages[self.page].append(op)

    # ------------------------------------------------------------ drawing
    def text(self, s, x, y, align="left"):
        s = "" if s is None else str(s)
        lines = s.split("\n")
        lh = self.size * LINE_HEIGHT_FACTOR / MM
        for i, line in enumerate(lines):
            w = self.text_width(line)
            xx = x - w if align == "right" else x - w / 2 if align == "center" else x
            self._op("text", line, xx, y + i * lh, self.font_name, self.size, self.text_color)

    def text_with_link(self, s, x, y, url):
        self.text(s, x, y)
        w = self.text_width(s)
        self._op("link", url, x, y - self.size / MM * 0.8, w, self.size / MM)

    def line(self, x1, y1, x2, y2):
        self._op("line", x1, y1, x2, y2, self.draw_color, self.line_width)

    def rect(self, x, y, w, h, style="S"):
        fill = "F" in style
        stroke = "D" in style or style == "S"
        self._op("rect", x, y, w, h, self.fill_color if fill else None, self.draw_color if stroke else None, self.line_width)

    def add_image(self, data: bytes, x, y, w, h):
        self._op("image", data, x, y, w, h)

    @staticmethod
    def image_size(data: bytes):
        return ImageReader(io.BytesIO(data)).getSize()

    # ------------------------------------------------------------ output
    def output(self) -> bytes:
        buf = io.BytesIO()
        c = rl_canvas.Canvas(buf, pagesize=(self.width * MM, self.height * MM), pageCompression=1)
        H = self.height
        for ops in self.pages:
            for op in ops:
                kind = op[0]
                if kind == "text":
                    _, s, x, y, font, size, color = op
                    c.setFillColorRGB(*color)
                    c.setFont(font, size)
                    c.drawString(x * MM, (H - y) * MM, s)
                elif kind == "line":
                    _, x1, y1, x2, y2, color, lw = op
                    c.setStrokeColorRGB(*color)
                    c.setLineWidth(lw * MM)
                    c.line(x1 * MM, (H - y1) * MM, x2 * MM, (H - y2) * MM)
                elif kind == "rect":
                    _, x, y, w, h, fill, stroke, lw = op
                    if fill:
                        c.setFillColorRGB(*fill)
                    if stroke:
                        c.setStrokeColorRGB(*stroke)
                        c.setLineWidth(lw * MM)
                    c.rect(x * MM, (H - y - h) * MM, w * MM, h * MM, stroke=1 if stroke else 0, fill=1 if fill else 0)
                elif kind == "image":
                    _, data, x, y, w, h = op
                    try:
                        c.drawImage(
                            ImageReader(io.BytesIO(data)), x * MM, (H - y - h) * MM, w * MM, h * MM, mask="auto"
                        )
                    except Exception:  # noqa: BLE001 - a broken image must not break the document
                        pass
                elif kind == "link":
                    _, url, x, y, w, h = op
                    c.linkURL(url, (x * MM, (H - y - h) * MM, (x + w) * MM, (H - y) * MM), relative=0)
            c.showPage()
        c.save()
        return buf.getvalue()


# ---------------------------------------------------------------- autoTable


class Cell:
    def __init__(self, content="", col_span=1, row_span=1, styles=None):
        self.content = "" if content is None else str(content)
        self.col_span = col_span
        self.row_span = row_span
        self.styles = styles or {}


def C(content="", colSpan=1, rowSpan=1, **styles):  # noqa: N803 - mirrors jsPDF option names
    return Cell(content, colSpan, rowSpan, styles)


def _wrap(text, font, size, max_w):
    out = []
    for para in str(text).split("\n"):
        words = para.split(" ")
        line = ""
        for word in words:
            trial = f"{line} {word}" if line else word
            if stringWidth(trial, font, size) / MM <= max_w or not line:
                line = trial
            else:
                out.append(line)
                line = word
        out.append(line)
    return out


def auto_table(
    doc: Doc,
    *,
    start_y,
    body,
    head=None,
    margin=None,
    styles=None,
    head_styles=None,
    column_styles=None,
    did_draw_cell=None,
):
    """
    Subset of jspdf-autotable used by the app: theme "grid", colSpan,
    rowSpan (header), per-cell/column styles (fontStyle, halign, valign,
    fillColor, cellWidth), page breaks with repeated header, didDrawCell.
    Returns the final Y and stores it on doc.last_table_final_y.
    """
    margin = {"left": 15, "right": 15, "top": 10, "bottom": 10, **(margin or {})}
    base = {
        "font": "helvetica",
        "fontStyle": "normal",
        "fontSize": 10,
        "cellPadding": 1.5,
        "lineWidth": 0.1,
        "lineColor": (0, 0, 0),
        "textColor": (0, 0, 0),
        "halign": "left",
        "valign": "top",
        "fillColor": None,
        "minCellHeight": 0,
        **(styles or {}),
    }
    head_base = {**base, **(head_styles or {})}
    column_styles = column_styles or {}
    head = head or []

    def norm_rows(rows):
        return [[c if isinstance(c, Cell) else Cell(c) for c in r] for r in rows]

    head_rows, body_rows = norm_rows(head), norm_rows(body)

    # Grid positions (handles colSpan/rowSpan).
    def layout(rows):
        placed, occupied = [], set()
        for ri, r in enumerate(rows):
            col = 0
            for cell in r:
                while (ri, col) in occupied:
                    col += 1
                placed.append((ri, col, cell))
                for dr in range(cell.row_span):
                    for dc in range(cell.col_span):
                        occupied.add((ri + dr, col + dc))
                col += cell.col_span
        ncols = max((c + cell.col_span for _, c, cell in placed), default=0)
        return placed, ncols

    head_placed, nh = layout(head_rows)
    body_placed, nb = layout(body_rows)
    # Like autotable, the column count comes from the header (else the first
    # body row); cells past the last column are dropped, spans are clamped.
    ncols = nh or (sum(c.col_span for c in body_rows[0]) if body_rows else 0) or len(column_styles)

    def clamp(placed):
        out = []
        for ri, ci, cell in placed:
            if ci >= ncols:
                continue
            if ci + cell.col_span > ncols:
                cell.col_span = ncols - ci
            out.append((ri, ci, cell))
        return out

    head_placed, body_placed = clamp(head_placed), clamp(body_placed)

    # Column widths: fixed ones from columnStyles, the rest share what's left.
    table_w = doc.width - margin["left"] - margin["right"]
    widths = [None] * ncols
    for i in range(ncols):
        cw = column_styles.get(i, {}).get("cellWidth")
        if isinstance(cw, (int, float)):
            widths[i] = float(cw)
    free = [i for i, w in enumerate(widths) if w is None]
    remaining = max(table_w - sum(w for w in widths if w is not None), 10)
    for i in free:
        widths[i] = remaining / len(free)
    xs = [margin["left"]]
    for w in widths:
        xs.append(xs[-1] + w)

    def cell_style(cell, col, is_head):
        st = dict(head_base if is_head else base)
        if not is_head:  # autotable applies columnStyles to body cells only
            st.update({k: v for k, v in column_styles.get(col, {}).items() if k != "cellWidth"})
        st.update(cell.styles)
        return st

    def measure(placed, nrows, is_head):
        heights = [0.0] * nrows
        info = []
        for ri, ci, cell in placed:
            st = cell_style(cell, ci, is_head)
            font = FONTS.get((st["font"], st["fontStyle"]), DEFAULT_FONT)
            w = sum(widths[ci : ci + cell.col_span]) - 2 * st["cellPadding"]
            lines = _wrap(cell.content, font, st["fontSize"], max(w, 1))
            lh = st["fontSize"] * LINE_HEIGHT_FACTOR / MM
            h = max(len(lines) * lh + 2 * st["cellPadding"], st["minCellHeight"])
            info.append((ri, ci, cell, st, font, lines, lh))
            if cell.row_span == 1:
                heights[ri] = max(heights[ri], h)
        # Row-spanning cells: make sure the spanned rows are tall enough.
        for ri, ci, cell, st, font, lines, lh in info:
            if cell.row_span > 1:
                need = len(lines) * lh + 2 * st["cellPadding"]
                have = sum(heights[ri : ri + cell.row_span])
                if need > have:
                    heights[ri + cell.row_span - 1] += need - have
        return heights, info

    head_h, head_info = measure(head_placed, len(head_rows), True)
    body_h, body_info = measure(body_placed, len(body_rows), False)

    def draw_cell(x, y, w, h, st, font, lines, lh, section, ri, ci):
        fill = st.get("fillColor")
        doc.set_line_width(st["lineWidth"])
        doc.set_draw_color(*st["lineColor"])
        if fill is not None:
            doc.set_fill_color(*fill)
            doc.rect(x, y, w, h, "FD")
        else:
            doc.rect(x, y, w, h, "S")
        doc.set_font(st["font"], st["fontStyle"])
        doc.set_font_size(st["fontSize"])
        doc.set_text_color(*st["textColor"])
        pad = st["cellPadding"]
        text_h = len(lines) * lh
        if st["valign"] == "middle":
            top = y + (h - text_h) / 2
        elif st["valign"] == "bottom":
            top = y + h - pad - text_h
        else:
            top = y + pad
        ascent = st["fontSize"] / MM * 0.82
        for i, line in enumerate(lines):
            by = top + ascent + i * lh + (lh - st["fontSize"] / MM) / 2
            if st["halign"] == "right":
                doc.text(line, x + w - pad, by, "right")
            elif st["halign"] == "center":
                doc.text(line, x + w / 2, by, "center")
            else:
                doc.text(line, x + pad, by)
        if did_draw_cell:
            did_draw_cell({"section": section, "row": ri, "column": ci, "x": x, "y": y, "width": w, "height": h})

    def draw_section(info, heights, top, section):
        row_tops = [top]
        for h in heights:
            row_tops.append(row_tops[-1] + h)
        for ri, ci, cell, st, font, lines, lh in info:
            w = sum(widths[ci : ci + cell.col_span])
            h = sum(heights[ri : ri + cell.row_span])
            draw_cell(xs[ci], row_tops[ri], w, h, st, font, lines, lh, section, ri, ci)
        return row_tops[-1]

    bottom_limit = doc.height - margin["bottom"]
    y = start_y
    head_total = sum(head_h)
    if head_rows:
        if y + head_total + (body_h[0] if body_h else 0) > bottom_limit:
            doc.add_page()
            y = margin["top"]
        y = draw_section(head_info, head_h, y, "head")

    by_row = {}
    for item in body_info:
        by_row.setdefault(item[0], []).append(item)
    for ri in range(len(body_rows)):
        h = body_h[ri]
        if y + h > bottom_limit:
            doc.add_page()
            y = margin["top"]
            if head_rows:
                y = draw_section(head_info, head_h, y, "head")
        for _, ci, cell, st, font, lines, lh in by_row.get(ri, []):
            x = xs[ci]
            w = sum(widths[ci : ci + cell.col_span])
            hh = sum(body_h[ri : ri + cell.row_span])
            draw_cell(x, y, w, hh, st, font, lines, lh, "body", ri, ci)
        y += h

    doc.last_table_final_y = y
    return y
