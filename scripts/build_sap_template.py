"""
Builds api/sap/so_template.xlsx - a lean copy of one real SAP ByD
"New Sales Order" upload workbook (Excel add-in template).

Kept (the add-in needs them): XML maps, XML-mapped tables and single
cells, hidden Validation/ChangeHistory sheets, styles, SAP_* properties.
Removed (dead weight):
  - 13,700+ empty formatted rows on the Data sheet
  - ~1,240 leftover "BEx..." defined names from SAP BW
  - e-mail review-cycle document properties

    python scripts/build_sap_template.py path/to/UNLHPINV260901.xlsx
"""
import re
import sys
import zipfile
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "api" / "sap" / "so_template.xlsx"
JUNK_PROPS = {
    "_AdHocReviewCycleID", "_NewReviewCycle", "_EmailSubject", "_AuthorEmail",
    "_AuthorEmailDisplayName", "_PreviousAdHocReviewCycleID", "_ReviewingToolsShownOnce",
}


def slim_sheet(xml: str) -> str:
    head, rest = xml.split("<sheetData>", 1)
    data, tail = rest.split("</sheetData>", 1)
    rows = re.findall(r"<row [^>]*?(?:/>|>.*?</row>)", data, re.S)
    keep = [r for r in rows if int(re.search(r'r="(\d+)"', r).group(1)) <= 16]
    head = re.sub(r'<dimension ref="[^"]+"/>', '<dimension ref="A1:I16"/>', head)
    return head + "<sheetData>" + "".join(keep) + "</sheetData>" + tail


def slim_workbook(xml: str) -> str:
    return re.sub(r'<definedName [^>]*name="BEx[^"]*"[^>]*>[^<]*</definedName>', "", xml)


def slim_props(xml: str) -> str:
    def keep(m):
        return "" if m.group(2) in JUNK_PROPS else m.group(0)

    xml = re.sub(r'(<property [^>]*name="([^"]+)"[^>]*>.*?</property>)', keep, xml, flags=re.S)
    # renumber pid so they stay consecutive from 2
    n = iter(range(2, 1000))
    return re.sub(r'pid="\d+"', lambda _m: f'pid="{next(n)}"', xml)


def main(src):
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data = slim_sheet(data.decode()).encode()
            elif item.filename == "xl/workbook.xml":
                data = slim_workbook(data.decode()).encode()
            elif item.filename == "docProps/custom.xml":
                data = slim_props(data.decode()).encode()
            zout.writestr(item, data)
    print(f"{src} ({Path(src).stat().st_size:,} B) -> {OUT} ({OUT.stat().st_size:,} B)")


if __name__ == "__main__":
    main(sys.argv[1])
