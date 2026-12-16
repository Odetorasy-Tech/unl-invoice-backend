"""
Work Completion Certificate PDF - port of the frontend's generateWCCPdf.ts
(US Letter, landscape). Input is the same dict GET /api/wccs/:id returns.
"""
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from .jspdf import C, Doc, auto_table
from .invoices import safe_file_name


def _n(v):
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v))
    except Exception:  # noqa: BLE001
        return None


def money3(v):
    """Number.toLocaleString(undefined, {minimumFractionDigits: 2}) - 2 to 3 decimals."""
    d = _n(v)
    if d is None:
        return ""
    d = d.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    s = f"{d:,.3f}"
    return s[:-1] if s.endswith("0") else s


def fixed(v, places):
    d = _n(v)
    if d is None or d == 0:
        return ""
    return f"{d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP):f}"


def trimmed4(v):
    """Number(q).toFixed(4).replace(/\\.?0+$/, '')"""
    d = _n(v)
    if d is None or d == 0:
        return ""
    s = f"{d.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP):f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def truthy_money(v):
    d = _n(v)
    return money3(d) if d else ""


def wcc_pdf(wcc, client, signature_bytes=None, use_effective_quantity_only=False) -> bytes:
    doc = Doc("landscape", "letter")
    page_w = doc.width
    center = page_w / 2
    margin_x = 12
    content_w = page_w - margin_x * 2
    y = 10

    client_name = (client.get("name") or "").upper()
    client_abbrev = client.get("code") or wcc.get("clientName") or ""

    # Title banner
    banner_h = 11
    doc.set_fill_color(255, 192, 0)
    doc.set_draw_color(0, 0, 0)
    doc.set_line_width(0.2)
    doc.rect(margin_x, y, content_w, banner_h, "FD")
    doc.set_font("helvetica", "bold")
    doc.set_font_size(10)
    doc.set_text_color(0, 0, 0)
    doc.text(client_name, center, y + 4.8, "center")
    doc.set_font_size(9)
    doc.text("WORK COMPLETION CERTIFICATE (WCC)", center, y + 9, "center")
    y += banner_h

    line_items = wcc.get("lineItems") or []
    header_body = [
        ["Vendor Number:", wcc.get("vendorNumber") or "", "Remarks", wcc.get("remarks") or ""],
        ["Vendor Name:", wcc.get("vendorName") or "", "PR No:", wcc.get("prNo") or ""],
        ["Uniterm agreement no:", wcc.get("agreementNo") or "", "Po Number:", wcc.get("poNumber") or ""],
        ["Well name:", wcc.get("wellName") or "", "Number of items:", str(len(line_items))],
        [f"Network / Act. / Act. El. ({client_abbrev})", wcc.get("networkAct") or "", "JOB Description:", wcc.get("jobDescription") or ""],
        ["", "", "Service Entry #:", wcc.get("serviceEntryNumber") or ""],
    ]
    grey = (245, 245, 245)
    y = auto_table(
        doc,
        start_y=y,
        margin={"left": margin_x, "right": margin_x},
        body=header_body,
        styles={"fontSize": 7.5, "cellPadding": 1, "lineWidth": 0.1, "valign": "middle"},
        column_styles={
            0: {"cellWidth": 62, "fontStyle": "bold", "fillColor": grey},
            1: {"cellWidth": 86},
            2: {"cellWidth": 54, "fontStyle": "bold", "fillColor": grey},
            3: {"cellWidth": content_w - 62 - 86 - 54},
        },
    )

    y = auto_table(
        doc,
        start_y=y,
        margin={"left": margin_x, "right": margin_x},
        body=[[wcc.get("jobDescription") or ""]],
        styles={"fontSize": 8, "cellPadding": 1, "lineWidth": 0.1},
    )

    is_rig = wcc.get("wccType") == "RIG_RATE"
    detailed = is_rig and not use_effective_quantity_only
    mid = {"valign": "middle"}
    midc = {"valign": "middle", "halign": "center"}
    if detailed:
        head = [
            [
                C("Number", rowSpan=2, **mid),
                C("Agreement Service\nItem Number", rowSpan=2, **mid),
                C("DESCRIPTION", rowSpan=2, **mid),
                C("Actual QTY", rowSpan=2, **midc),
                C("UOM", rowSpan=2, **midc),
                C("Split(%)", rowSpan=2, **midc),
                C("Effective\nQTY", rowSpan=2, **midc),
                C("RATE", colSpan=2, halign="center"),
                C("TOTAL", colSpan=2, halign="center"),
            ],
            ["US$", "NGN", "US$", "NGN"],
        ]
    else:
        head = [
            [
                C("Number", rowSpan=2, **mid),
                C("Agreement Service\nItem Number", rowSpan=2, **mid),
                C("DESCRIPTION", rowSpan=2, **mid),
                C("QTY", rowSpan=2, **midc),
                C("RATE", colSpan=2, halign="center"),
                C("US$", rowSpan=2, **midc),
                C("NGN", rowSpan=2, **midc),
            ],
            ["US$", "NGN"],
        ]

    rows = []
    for idx, item in enumerate(line_items):
        if detailed:
            split = item.get("splitPercent")
            rows.append(
                [
                    str(idx + 1),
                    item.get("agreementServiceItemNumber") or "",
                    item.get("description") or "",
                    fixed(item.get("actualQty"), 2),
                    item.get("uom") or "",
                    str(split) if split not in (None, "") and _n(split) else "",
                    fixed(item.get("effectiveQty"), 3),
                    truthy_money(item.get("rateUsd")),
                    truthy_money(item.get("rateNgn")),
                    truthy_money(item.get("amountUsd")),
                    truthy_money(item.get("amountNgn")),
                ]
            )
        else:
            if is_rig:
                qty = item.get("effectiveQuantity") or item.get("effectiveQty") or item.get("actualQty")
            else:
                qty = item.get("quantity") if item.get("quantity") is not None else item.get("actualQty")
            rows.append(
                [
                    str(idx + 1),
                    item.get("agreementServiceItemNumber") or "",
                    item.get("description") or "",
                    trimmed4(qty),
                    truthy_money(item.get("rateUsd")),
                    truthy_money(item.get("rateNgn")),
                    truthy_money(item.get("amountUsd")),
                    truthy_money(item.get("amountNgn")),
                ]
            )
    total_usd, total_ngn = truthy_money(wcc.get("totalUsd")), truthy_money(wcc.get("totalNgn"))
    if detailed:
        rows.append(["TOTAL", "", "", "", "", "", "", "", "", total_usd, total_ngn])
        col_styles = {
            0: {"cellWidth": 10, "halign": "center"},
            1: {"cellWidth": 20, "halign": "center"},
            2: {"cellWidth": "auto"},
            3: {"cellWidth": 12, "halign": "center"},
            4: {"cellWidth": 10, "halign": "center"},
            5: {"cellWidth": 10, "halign": "center"},
            6: {"cellWidth": 15, "halign": "center"},
            7: {"cellWidth": 20, "halign": "right"},
            8: {"cellWidth": 20, "halign": "right"},
            9: {"cellWidth": 20, "halign": "right"},
            10: {"cellWidth": 20, "halign": "right"},
        }
    else:
        rows.append(["TOTAL", "", "", "", "", "", total_usd, total_ngn])
        col_styles = {
            0: {"cellWidth": 15, "halign": "center"},
            1: {"cellWidth": 25, "halign": "center"},
            2: {"cellWidth": "auto"},
            3: {"cellWidth": 15, "halign": "right"},
            4: {"cellWidth": 22, "halign": "right"},
            5: {"cellWidth": 22, "halign": "right"},
            6: {"cellWidth": 22, "halign": "right"},
            7: {"cellWidth": 22, "halign": "right"},
        }
    head_style = {"fillColor": (240, 240, 240), "fontStyle": "bold", "cellPadding": 1.2}
    y = auto_table(
        doc,
        start_y=y,
        margin={"left": margin_x, "right": margin_x},
        head=head,
        body=rows,
        styles={"fontSize": 7, "cellPadding": 1.2, "lineWidth": 0.1},
        head_styles=head_style,
        column_styles=col_styles,
    ) + 4

    today = datetime.now(ZoneInfo("Africa/Lagos")).strftime("%d/%b/%y")
    first_word = (client.get("name") or "").split(" ")[0]

    def put_signature(cell):
        if not signature_bytes or cell["section"] != "body" or cell["row"] != 0 or cell["column"] != 4:
            return
        pad = 1.5
        w = min(cell["width"] - pad * 2, 35)
        h = min(cell["height"] - pad * 2, 12)
        doc.add_image(signature_bytes, cell["x"] + (cell["width"] - w) / 2, cell["y"] + (cell["height"] - h) / 2, w, h)

    auto_table(
        doc,
        start_y=y,
        margin={"left": margin_x, "right": margin_x},
        head=[["Action", "Name", "REF INDICATOR", "Date", "Sign"]],
        body=[
            ["Signed For and on behalf of Vendor", wcc.get("preparedByName") or "", wcc.get("preparedByTitle") or "", today, ""],
            [f"For and on behalf of {first_word}", "", "", "", ""],
            ["", "", "", "", ""],
        ],
        styles={"fontSize": 7.5, "cellPadding": 1.8, "lineWidth": 0.1, "valign": "middle"},
        head_styles={"fillColor": (240, 240, 240), "fontStyle": "bold", "cellPadding": 1.8},
        did_draw_cell=put_signature,
    )
    return doc.output()


TYPE_LABELS = {"RIG_RATE": "RIG RATE", "CATERING": "CATERING"}


def wcc_file_name(wcc) -> str:
    """
    'WCC FOR <JOB DESCRIPTION>.pdf'; rig rate / catering WCCs also carry the
    type and well name: 'WCC FOR <JOB DESCRIPTION> - RIG RATE - <WELL>.pdf'.
    Same rule as the frontend's wccFileName() helper.
    """
    items = wcc.get("lineItems") or []
    job = (wcc.get("jobDescription") or (items[0].get("description") if items else "") or "").strip()
    parts = [job.upper()] if job else []
    if wcc.get("wccType") in TYPE_LABELS:
        parts.append(TYPE_LABELS[wcc["wccType"]])
        if (wcc.get("wellName") or "").strip():
            parts.append(wcc["wellName"].strip())
    name = " - ".join(parts) or (wcc.get("wccNumber") or "WCC")
    return safe_file_name(f"WCC FOR {name}.pdf")
