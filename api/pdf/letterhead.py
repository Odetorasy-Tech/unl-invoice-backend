"""
Letterhead and footer stamped on every invoice page - ported from the
frontend's src/lib/pdf-layout.ts so server PDFs match the browser ones.
"""
from dataclasses import dataclass
from pathlib import Path

from .jspdf import Doc

PAGE_WIDTH = 210
MARGIN_X = 15
LOGO_BYTES = (Path(__file__).with_name("unl-logo.png")).read_bytes()

COMPANY_NAME = "Uniterm Nigeria Limited"


@dataclass(frozen=True)
class PageLayout:
    top_y: float = 42
    bottom_y: float = 272
    footer_line_y: float = 279
    directors_y: float = 284
    revision_y: float = 284


DEFAULT_LAYOUT = PageLayout()


def table_margin(doc: Doc, layout: PageLayout, right_extra=0):
    return {"left": MARGIN_X, "right": MARGIN_X + right_extra, "top": layout.top_y, "bottom": doc.height - layout.bottom_y}


def ensure_space(doc: Doc, y, needed, layout: PageLayout):
    if y + needed <= layout.bottom_y:
        return y
    doc.add_page()
    return layout.top_y


def _office(doc: Doc, office: dict, x, y):
    """Four address lines, then the email link or a bold extra line (e.g. "RC: ...")."""
    doc.set_font("times", "italic")
    doc.set_text_color(0, 0, 0)
    for i, line in enumerate((office.get("lines") or [])[:4]):
        doc.text(str(line), x, y + i * 4)
    if office.get("email"):
        doc.text("Email: ", x, y + 16)
        doc.set_text_color(0, 0, 255)
        doc.text_with_link(office["email"], x + 9, y + 16, f"mailto:{office['email']}")
        doc.set_text_color(0, 0, 0)
    elif office.get("extra"):
        doc.set_font("times", "bold")
        doc.text(str(office["extra"]), x, y + 16)


def _letterhead(doc: Doc):
    from api.lib import business

    y = 15
    doc.set_font_size(9)
    offices = business.company_profile()["offices"] or []
    if offices:
        _office(doc, offices[0], MARGIN_X, y)
    if len(offices) > 1:
        _office(doc, offices[1], PAGE_WIDTH - MARGIN_X - 40, y)

    logo_w = 24
    doc.add_image(LOGO_BYTES, PAGE_WIDTH / 2 - logo_w / 2, y - 2, logo_w, logo_w * 0.5)

    doc.set_draw_color(255, 153, 0)
    doc.set_line_width(0.4)
    doc.line(MARGIN_X, y + 20, PAGE_WIDTH - MARGIN_X, y + 20)


def _footer(doc: Doc, layout: PageLayout):
    doc.set_draw_color(255, 153, 0)
    doc.set_line_width(0.4)
    doc.line(MARGIN_X, layout.footer_line_y, PAGE_WIDTH - MARGIN_X, layout.footer_line_y)
    doc.set_font("times", "bold")
    doc.set_font_size(6)
    doc.set_text_color(0, 0, 0)
    from api.lib import business

    p = business.company_profile()
    doc.text(p["directorsLine"] or "", MARGIN_X, layout.directors_y)
    doc.text(p["formRevision"] or "", PAGE_WIDTH - MARGIN_X, layout.revision_y, "right")


def decorate_pages(doc: Doc, layout: PageLayout = DEFAULT_LAYOUT):
    for n in range(1, doc.page_count() + 1):
        doc.set_page(n)
        _letterhead(doc)
        _footer(doc, layout)
