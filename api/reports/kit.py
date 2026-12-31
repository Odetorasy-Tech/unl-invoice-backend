"""
The report kit: one look for every PDF report (statements, payment records, payment and ageing reports).

The same design system as the app, set for paper:
- a 12-column grid (14 mm margins, 4 mm gutters): every block and table column takes whole columns;
- one type scale, in points: caption 7 · label 8 · body 9 · lead 10.5 · title 12 · figure 17 · heading 20 · display 28,
  in Inter with Instrument Serif italic for the accent word (the app's own fonts, embedded);
- two accents: brand orange for identity and emphasis, teal for money coming in; red only for overdue;
- a hero band on the first page, drawn from the dashboard's own WebGL hexagon field (assets/report-hero-*.jpg);
- reading order as the visual hierarchy: hero, then the key figures, then the breakdown, then the detail;
- what a printed page can do in place of motion: the table header and a slim running header repeat on every
  page, every page is numbered "x of y", sections are PDF bookmarks, and document numbers can link to the app.

Coordinates: millimetres from the top-left of the page; ReportLab draws from the bottom-left, converted here.
"""
import io
from datetime import datetime
from pathlib import Path

from django.utils import timezone
from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas

from api.lib.business import company_profile

MM = 72 / 25.4
HERE = Path(__file__).resolve().parent
FONTS = HERE.parent / "pdf" / "fonts"
ASSETS = HERE / "assets"
LOGO = HERE.parent / "pdf" / "unl-logo.png"

# ---------------------------------------------------------------- tokens

INK = HexColor("#1C1712")
MUTED = HexColor("#6F655B")
FAINT = HexColor("#A39889")
RULE = HexColor("#E6DDD0")
PAPER = HexColor("#FFFFFF")
WASH = HexColor("#FAF6F0")      # tiles, table header
ZEBRA = HexColor("#FCFAF7")
BAND = HexColor("#16120E")       # hero band (matches the app's dark card)
BRAND = HexColor("#E8851A")      # accent 1: identity, emphasis
BRAND_INK = HexColor("#A8520A")  # brand orange dark enough for text on white
TEAL = HexColor("#1A7A70")       # accent 2: money in (received, paid, net)
TEAL_WASH = HexColor("#E9F4F2")
RED = HexColor("#B42318")
ON_BAND = HexColor("#F6EFE4")
ON_BAND_MUTED = HexColor("#B9AE9F")

SIZE = {"caption": 7, "label": 8, "body": 9, "lead": 10.5, "title": 12, "figure": 17, "heading": 20, "display": 28}

MARGIN = 14.0
GUTTER = 4.0
HERO_H = 46.0
RUN_HEADER_H = 13.0
FOOTER_H = 14.0

_fonts_ready = False


def _fonts():
    global _fonts_ready
    if _fonts_ready:
        return
    for name, file in (("Inter", "Inter-400.ttf"), ("Inter-Medium", "Inter-500.ttf"), ("Inter-SemiBold", "Inter-600.ttf"),
                       ("Inter-Bold", "Inter-700.ttf"), ("Serif-Italic", "InstrumentSerif-Italic.ttf")):
        pdfmetrics.registerFont(TTFont(name, str(FONTS / file)))
    _fonts_ready = True


def money(n, cur="") -> str:
    sym = {"NGN": "₦", "USD": "$"}.get(cur, f"{cur} " if cur else "")
    n = float(n or 0)
    s = f"{abs(n):,.2f}"
    return f"-{sym}{s}" if n < 0 else f"{sym}{s}"


def plain(n) -> str:
    n = float(n or 0)
    return f"{n:,.2f}"


def nice_date(value) -> str:
    if not value:
        return "–"
    try:
        d = value if hasattr(value, "strftime") else datetime.fromisoformat(str(value)[:10])
        return d.strftime("%d %b %Y")
    except ValueError:
        return str(value)[:10]


def app_url(path: str) -> str | None:
    from django.conf import settings

    base = (getattr(settings, "CORS_ALLOWED_ORIGINS", None) or [""])[0].rstrip("/")
    return f"{base}{path}" if base and path else None


# ---------------------------------------------------------------- the canvas: page x of y, running header, footer


class _Canvas(rl_canvas.Canvas):
    """Keeps every page, then stamps the running header (page 2+) and the footer with 'Page x of y'."""

    def __init__(self, *args, report=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = []
        self._report = report

    def showPage(self):  # noqa: N802 - ReportLab name
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for i, state in enumerate(self._pages, start=1):
            self.__dict__.update(state)
            self._report._chrome(self, i, total)
            super().showPage()
        super().save()


class Report:
    def __init__(self, title: str, accent: str = "", *, subtitle: str = "", reference: tuple[str, str] | None = None,
                 orientation="portrait", author="", subject=""):
        """title: e.g. "Statement"; accent: the serif italic part, e.g. "of account"; reference: (label, value) top right."""
        _fonts()
        self.title, self.accent, self.subtitle, self.reference = title, accent, subtitle, reference
        self.pagesize = landscape(A4) if orientation == "landscape" else A4
        self.W, self.H = self.pagesize[0] / MM, self.pagesize[1] / MM
        self.company = company_profile()
        self.buf = io.BytesIO()
        self.c = _Canvas(self.buf, pagesize=self.pagesize, report=self)
        full_title = f"{title} {accent}".strip()
        self.c.setTitle(f"{full_title} - {self.company.get('legalName', '')}".strip(" -"))
        self.c.setAuthor(author or self.company.get("legalName", ""))
        self.c.setSubject(subject or full_title)
        self.c.setCreator("Uniterm Invoice")
        self.generated = timezone.localtime()
        self.page = 1
        self._hero()
        self.y = HERO_H + 8

    # ---------------- grid
    @property
    def col(self) -> float:
        return (self.W - 2 * MARGIN - 11 * GUTTER) / 12

    def x(self, start_col: int) -> float:
        """Left edge (mm) of grid column start_col (0..11)."""
        return MARGIN + start_col * (self.col + GUTTER)

    def span(self, n: int) -> float:
        """Width (mm) of n grid columns, gutters inside included."""
        return n * self.col + (n - 1) * GUTTER

    # ---------------- drawing helpers (mm from the top)
    def _Y(self, y_mm: float) -> float:
        return (self.H - y_mm) * MM

    def text(self, x, y, s, size="body", font="Inter", color=INK, align="left"):
        c = self.c
        pt = SIZE[size] if isinstance(size, str) else size
        c.setFont(font, pt)
        c.setFillColor(color)
        s = "" if s is None else str(s)
        if align == "right":
            c.drawRightString(x * MM, self._Y(y), s)
        elif align == "center":
            c.drawCentredString(x * MM, self._Y(y), s)
        else:
            c.drawString(x * MM, self._Y(y), s)

    def width(self, s, size="body", font="Inter") -> float:
        pt = SIZE[size] if isinstance(size, str) else size
        return stringWidth(str(s), font, pt) / MM

    def fit(self, s, max_w, size="body", font="Inter") -> str:
        s = "" if s is None else str(s)
        if self.width(s, size, font) <= max_w:
            return s
        while s and self.width(s + "…", size, font) > max_w:
            s = s[:-1]
        return s + "…"

    def shrink(self, s, max_w, size="body", font="Inter", floor=7.0) -> float:
        """The largest point size, from size down to floor, at which s fits max_w (numbers are never cut)."""
        pt = float(SIZE[size] if isinstance(size, str) else size)
        while pt > floor and self.width(s, pt, font) > max_w:
            pt -= 0.5
        return pt

    def rect(self, x, y, w, h, fill=None, stroke=None, radius=0, line=0.4):
        c = self.c
        c.setLineWidth(line)
        if fill is not None:
            c.setFillColor(fill)
        if stroke is not None:
            c.setStrokeColor(stroke)
        args = (x * MM, self._Y(y + h), w * MM, h * MM)
        if radius:
            c.roundRect(*args, radius * MM, stroke=1 if stroke is not None else 0, fill=1 if fill is not None else 0)
        else:
            c.rect(*args, stroke=1 if stroke is not None else 0, fill=1 if fill is not None else 0)

    def line(self, x1, y1, x2, y2, color=RULE, width=0.4):
        self.c.setStrokeColor(color)
        self.c.setLineWidth(width)
        self.c.line(x1 * MM, self._Y(y1), x2 * MM, self._Y(y2))

    def link(self, url, x, y_top, w, h):
        if url:
            self.c.linkURL(url, (x * MM, self._Y(y_top + h), (x + w) * MM, self._Y(y_top)), relative=0)

    # ---------------- page furniture
    def _hero(self):
        """First page: the hexagon band, logo, title with its serif accent, and the reference."""
        c = self.c
        hero = ASSETS / ("report-hero-landscape.jpg" if self.W > self.H else "report-hero-a4.jpg")
        self.rect(0, 0, self.W, HERO_H, fill=BAND)
        if hero.exists():
            c.drawImage(ImageReader(str(hero)), 0, self._Y(HERO_H), self.W * MM, HERO_H * MM)
        if LOGO.exists():
            c.drawImage(ImageReader(str(LOGO)), self.x(0) * MM, self._Y(17), 26 * MM, 26 * 157 / 370 * MM, mask="auto")
        # title: Inter bold + Instrument Serif italic accent (as in the app's headings)
        x, y = self.x(0), 33
        self.text(x, y, self.title, "display", "Inter-Bold", ON_BAND)
        if self.accent:
            self.text(x + self.width(self.title + " ", "display", "Inter-Bold"), y, self.accent, 31, "Serif-Italic", BRAND)
        if self.subtitle:
            self.text(x, y + 7, self.subtitle, "label", "Inter", ON_BAND_MUTED)
        if self.reference:
            label, value = self.reference
            right = self.x(11) + self.col
            self.text(right, 12, label.upper(), "caption", "Inter-SemiBold", ON_BAND_MUTED, "right")
            self.text(right, 19.5, value, "title", "Inter-Bold", ON_BAND, "right")
        self.text(self.x(11) + self.col, 40, f"Generated {self.generated:%d %b %Y, %H:%M}", "caption", "Inter", ON_BAND_MUTED, "right")
        self.c.bookmarkPage("top")
        self.c.addOutlineEntry(f"{self.title} {self.accent}".strip(), "top", level=0)

    def _chrome(self, c, page, total):
        """Stamped on every page at the end: running header from page 2, footer with page x of y."""
        if page > 1:
            c.setFillColor(BAND)
            c.rect(0, (self.H - RUN_HEADER_H + 4) * MM, self.W * MM, (RUN_HEADER_H - 4) * MM, stroke=0, fill=1)
            c.setFillColor(BRAND)
            c.rect(0, (self.H - RUN_HEADER_H + 4) * MM, self.W * MM, 0.6 * MM, stroke=0, fill=1)
            c.setFont("Inter-SemiBold", SIZE["label"])
            c.setFillColor(ON_BAND)
            c.drawString(MARGIN * MM, (self.H - 6.4) * MM, f"{self.title} {self.accent}".strip())
            if self.reference:
                c.setFont("Inter", SIZE["label"])
                c.setFillColor(ON_BAND_MUTED)
                c.drawRightString((self.W - MARGIN) * MM, (self.H - 6.4) * MM, f"{self.reference[0]} {self.reference[1]}")
        # footer: orange hairline, company line, page x of y
        fy = FOOTER_H - 5
        c.setStrokeColor(BRAND)
        c.setLineWidth(0.6)
        c.line(MARGIN * MM, (fy + 3.2) * MM, (MARGIN + 18) * MM, (fy + 3.2) * MM)
        c.setStrokeColor(RULE)
        c.setLineWidth(0.3)
        c.line((MARGIN + 18) * MM, (fy + 3.2) * MM, (self.W - MARGIN) * MM, (fy + 3.2) * MM)
        office = (self.company.get("offices") or [{}])[0]
        bits = [self.company.get("legalName", "")]
        if office.get("lines"):
            bits.append(", ".join(x.strip(" ,") for x in office["lines"][:3]))
        if self.company.get("tinNumber"):
            bits.append(f"TIN {self.company['tinNumber']}")
        c.setFont("Inter", SIZE["caption"])
        c.setFillColor(MUTED)
        foot = "  ·  ".join(b for b in bits if b)
        max_w = (self.W - 2 * MARGIN - 30) * MM
        while foot and stringWidth(foot, "Inter", SIZE["caption"]) > max_w:
            foot = foot[:-2]
        c.drawString(MARGIN * MM, fy * MM, foot)
        c.setFont("Inter-SemiBold", SIZE["caption"])
        c.setFillColor(INK)
        c.drawRightString((self.W - MARGIN) * MM, fy * MM, f"Page {page} of {total}")

    def top(self) -> float:
        return RUN_HEADER_H + 6 if self.page > 1 else HERO_H + 8

    def bottom(self) -> float:
        return self.H - FOOTER_H - 4

    def new_page(self):
        self.c.showPage()
        self.page += 1
        self.y = self.top()

    def ensure(self, needed_mm: float):
        if self.y + needed_mm > self.bottom():
            self.new_page()

    # ---------------- blocks
    def section(self, title: str, note: str = "", bookmark: bool = True):
        """Section heading on the grid, with a short orange rule; a PDF bookmark too."""
        self.ensure(16)
        self.y += 2
        self.text(self.x(0), self.y + 4, title, "title", "Inter-SemiBold", INK)
        if note:
            self.text(self.x(11) + self.col, self.y + 4, note, "label", "Inter", MUTED, "right")
        self.rect(self.x(0), self.y + 6.4, 12, 0.7, fill=BRAND)
        if bookmark:
            key = f"s{self.page}-{int(self.y)}-{abs(hash(title)) % 10000}"
            self.c.bookmarkPage(key, fit="XYZ", top=self._Y(self.y - 2))
            self.c.addOutlineEntry(title, key, level=1)
        self.y += 11

    def tiles(self, items: list[dict]):
        """Key figures on the grid. item: {label, value, hint?, span (columns), tone? 'in'|'warn', lead?}."""
        lead_h, h = 25.0, 19.0
        row_h = lead_h if any(i.get("lead") for i in items) else h
        self.ensure(row_h + 4)
        col = 0
        for it in items:
            span = it.get("span", 3)
            if col + span > 12:
                self.y += row_h + GUTTER
                col = 0
                self.ensure(row_h + 4)
            x, w = self.x(col), self.span(span)
            tone = it.get("tone")
            fill = TEAL_WASH if tone == "in" else WASH
            self.rect(x, self.y, w, row_h, fill=fill, stroke=RULE if tone != "in" else HexColor("#CFE6E2"), radius=2.2)
            self.text(x + 3.5, self.y + 5.6, it["label"], "label", "Inter-Medium", TEAL if tone == "in" else MUTED)
            vcolor = TEAL if tone == "in" else RED if tone == "warn" else INK
            vsize = self.shrink(it["value"], w - 7, "figure" if it.get("lead") else 13, "Inter-Bold", 10)
            self.text(x + 3.5, self.y + (14.5 if it.get("lead") else 12.6), self.fit(it["value"], w - 7, vsize, "Inter-Bold"),
                      vsize, "Inter-Bold", vcolor)
            if it.get("hint"):
                self.text(x + 3.5, self.y + row_h - 3.2, self.fit(it["hint"], w - 7, "caption"), "caption", "Inter", MUTED)
            col += span
        self.y += row_h + 6

    def facts(self, pairs: list[tuple[str, str]], per_row: int = 3):
        """Label/value pairs laid on the grid (4 columns each when 3 per row)."""
        span = 12 // per_row
        rows = [pairs[i:i + per_row] for i in range(0, len(pairs), per_row)]
        for row in rows:
            self.ensure(12)
            for i, (label, value) in enumerate(row):
                x = self.x(i * span)
                self.text(x, self.y + 3, label, "caption", "Inter-Medium", MUTED)
                self.text(x, self.y + 8, self.fit(value, self.span(span) - 2, "body", "Inter-SemiBold"), "body", "Inter-SemiBold", INK)
            self.y += 12
        self.y += 2

    def bar(self, segments: list[tuple[str, float, Color]], cur: str = "", caption: str = ""):
        """A stacked bar across all 12 columns (e.g. ageing), with a legend under it."""
        total = sum(max(0.0, float(v)) for _, v, _ in segments) or 1.0
        self.ensure(22)
        x0, w = self.x(0), self.span(12)
        if caption:
            self.text(x0, self.y + 3, caption, "label", "Inter-Medium", MUTED)
            self.y += 5
        x = x0
        self.rect(x0, self.y, w, 5, fill=WASH, radius=2.5)
        drawn = [(lbl, v, col) for lbl, v, col in segments if float(v) > 0]
        for i, (lbl, v, col) in enumerate(drawn):
            sw = w * float(v) / total
            self.rect(x, self.y, sw, 5, fill=col, radius=2.5 if len(drawn) == 1 else 0)
            x += sw
        self.y += 9
        # legend on the grid: 2 columns each
        for i, (lbl, v, col) in enumerate(segments):
            gx = self.x((i * 2) % 12)
            if i and i % 6 == 0:
                self.y += 9
            self.rect(gx, self.y - 0.6, 2.6, 2.6, fill=col, radius=0.6)
            self.text(gx + 4, self.y + 1.6, lbl, "caption", "Inter-Medium", MUTED)
            label = money(v, cur)
            pt = self.shrink(label, self.span(2) - 5, "label", "Inter-SemiBold", 6)
            self.text(gx + 4, self.y + 5.6, self.fit(label, self.span(2) - 5, pt, "Inter-SemiBold"), pt, "Inter-SemiBold", INK)
        self.y += 11

    def table(self, columns: list[dict], rows: list[dict], totals: list[dict] | None = None, *, zebra=True):
        """
        columns: [{key, label, span (grid columns, all spans = 12), align 'left'|'right'|'center', money?, bold?,
                   tone? 'in'|'warn' (colour of the values), link? (row key holding a URL)}]
        Header repeats on every page; long text is cut to fit its columns.
        """
        assert abs(sum(c["span"] for c in columns) - 12) < 1e-6, "table columns must take the 12 grid columns"
        head_h, row_h = 8.0, 7.2
        xs, col = [], 0
        for c in columns:
            xs.append((self.x(col), self.span(c["span"])))
            col += c["span"]

        def header():
            self.rect(MARGIN, self.y, self.W - 2 * MARGIN, head_h, fill=WASH)
            self.line(MARGIN, self.y + head_h, self.W - MARGIN, self.y + head_h, INK, 0.5)
            for c, (x, w) in zip(columns, xs):
                lbl = self.fit(c["label"], w, "caption", "Inter-SemiBold")
                ax = x + w if c.get("align") == "right" else x + w / 2 if c.get("align") == "center" else x
                self.text(ax, self.y + 5.2, lbl, "caption", "Inter-SemiBold", MUTED, c.get("align", "left"))
            self.y += head_h

        def cell_text(c, r, total_row=False):
            v = r.get(c["key"])
            if total_row and v in (None, ""):
                return ""
            if c.get("money"):
                return plain(v) if v not in (None, "") else "–"
            return "–" if v in (None, "") else str(v)

        def draw_row(r, i, total_row=False):
            # row options: _head (a bold heading row inside the table), _rule (a thick line above: a new group)
            if r.get("_head"):
                self.rect(MARGIN, self.y, self.W - 2 * MARGIN, row_h, fill=WASH)
            elif zebra and i % 2 == 1 and not total_row:
                self.rect(MARGIN, self.y, self.W - 2 * MARGIN, row_h, fill=ZEBRA)
            if r.get("_rule"):
                self.line(MARGIN, self.y, self.W - MARGIN, self.y, INK, 1.1)
            if r.get("_head"):  # its text runs across the row from the second column, no dashes
                hx = xs[1][0] if len(xs) > 1 else xs[0][0]
                key = columns[1]["key"] if len(columns) > 1 else columns[0]["key"]
                txt = self.fit(str(r.get(key) or ""), self.W - MARGIN - hx, "body", "Inter-Bold")
                self.text(hx, self.y + 4.9, txt, "body", "Inter-Bold", INK)
                self.y += row_h
                return
            for c, (x, w) in zip(columns, xs):
                font = "Inter-Bold" if (total_row or r.get("_head")) else "Inter-SemiBold" if c.get("bold") else "Inter"
                raw = cell_text(c, r, total_row)
                pt = self.shrink(raw, w - 0.5, "body", font, 6.5 if (c.get("money") or c.get("align") == "right") else 8)
                # numbers are never cut: at the smallest size they may run a little into the gutter
                txt = raw if (c.get("money") or c.get("align") == "right") else self.fit(raw, w - 0.5, pt, font)
                ax = x + w if c.get("align") == "right" else x + w / 2 if c.get("align") == "center" else x
                color = INK
                v = r.get(c["key"])
                if c.get("tone") == "in" and not total_row:
                    color = TEAL
                if c.get("tone") == "warn" and isinstance(v, (int, float)) and v > 0:
                    color = RED
                if c.get("money") and isinstance(v, (int, float)) and v < 0:
                    color = RED
                self.text(ax, self.y + 4.9, txt, pt, font, color, c.get("align", "left"))
                if c.get("link") and r.get(c["link"]) and not total_row:
                    self.link(r[c["link"]], x, self.y, w, row_h)
            if not total_row:
                self.line(MARGIN, self.y + row_h, self.W - MARGIN, self.y + row_h, RULE, 0.25)
            self.y += row_h

        self.ensure(head_h + row_h * 2)
        header()
        for i, r in enumerate(rows):
            if self.y + row_h > self.bottom():
                self.new_page()
                header()
            draw_row(r, i)
        for t in totals or []:
            if self.y + row_h + 1 > self.bottom():
                self.new_page()
                header()
            self.line(MARGIN, self.y + 0.4, self.W - MARGIN, self.y + 0.4, INK, 0.7)
            self.y += 0.8
            draw_row(t, 0, total_row=True)
        self.y += 6

    def wrap(self, s: str, max_w: float, size="body", font="Inter") -> list[str]:
        lines, line = [], ""
        for word in str(s).split():
            test = f"{line} {word}".strip()
            if line and self.width(test, size, font) > max_w:
                lines.append(line)
                line = word
            else:
                line = test
        return lines + ([line] if line else [])

    def note(self, s: str):
        """A muted paragraph across the 8 left columns (a comfortable line length)."""
        lines = self.wrap(s, self.span(8))
        self.ensure(5 * len(lines) + 4)
        for i, ln in enumerate(lines):
            self.text(self.x(0), self.y + 3 + i * 4.6, ln, "body", "Inter", MUTED)
        self.y += 4.6 * len(lines) + 4

    def output(self) -> bytes:
        self.c.showPage()
        self.c.save()
        return self.buf.getvalue()


# ageing colours: from teal (not due yet) through brand orange to red (oldest)
AGEING_COLOURS = {
    "Not due": HexColor("#2E9C8F"),
    "1-30 days": HexColor("#F2B266"),
    "31-60 days": HexColor("#E8851A"),
    "61-90 days": HexColor("#C25B12"),
    "Over 90 days": HexColor("#B42318"),
    "No due date": HexColor("#C9BFB2"),
}
