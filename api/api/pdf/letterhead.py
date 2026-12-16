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


def _letterhead(doc: Doc):
    y = 15
    doc.set_font("times", "italic")
    doc.set_font_size(9)
    doc.set_text_color(0, 0, 0)
    left = [
        "Plot 7C Elf Road, Off Mother Cat,",
        "Trans Amadi Ind. Layout",
        "Port Harcourt, Rivers State. Nigeria",
        "Tel: +234(0)8152778561",
    ]
    for i, line in enumerate(left):
        doc.text(line, MARGIN_X, y + i * 4)
    doc.text("Email: ", MARGIN_X, y + 16)
    doc.set_text_color(0, 0, 255)
    doc.text_with_link("info@unitermintl.com", MARGIN_X + 9, y + 16, "mailto:info@unitermintl.com")
    doc.set_text_color(0, 0, 0)

    right_x = PAGE_WIDTH - MARGIN_X - 40
    right = [
        "No. 13A Anifowoshe Street",
        "Off Adeola Odeku Street,",
        "Victoria Island (V/I), Lagos",
        "+234(0)8152778561",
    ]
    for i, line in enumerate(right):
        doc.text(line, right_x, y + i * 4)
    doc.set_font("times", "bold")
    doc.text("RC: 504498", right_x, y + 16)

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
    doc.text("Directors: Dr. Obioha Okoroafor, Engr. Austin Omobhude", MARGIN_X, layout.directors_y)
    doc.text("UNL-ADMIN-FM-01 Rev.: 4 16-07-2026", PAGE_WIDTH - MARGIN_X, layout.revision_y, "right")


def decorate_pages(doc: Doc, layout: PageLayout = DEFAULT_LAYOUT):
    for n in range(1, doc.page_count() + 1):
        doc.set_page(n)
        _letterhead(doc)
        _footer(doc, layout)
