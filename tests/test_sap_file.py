import zipfile
from datetime import date, datetime
from io import BytesIO

from openpyxl import load_workbook

from api.sap.upload_file import SalesOrder, SoItem, build_sales_order_file, read_sales_order_file


def make(items):
    so = SalesOrder(
        account_id="UNC103",
        description="REIMBURSEMENT FOR CLIP WIRES & <RAGS>",
        external_reference="UNLBDINV261141",
        sales_unit="U1110",
        posting_date=date(2026, 12, 14),
        currency="NGN",
        items=items,
    )
    return build_sales_order_file(so, now=datetime(2026, 12, 14, 10, 30, 0, 123456), sender_id="ABC-GUID")


def test_values_written_where_sap_reads_them():
    data = make([SoItem("6066"), SoItem("6067")])
    ws = load_workbook(BytesIO(data))["Data"]
    assert ws["C5"].value == "UNC103"
    assert ws["C7"].value == "REIMBURSEMENT FOR CLIP WIRES & <RAGS>"
    assert ws["C8"].value == "UNLBDINV261141"
    assert ws["C9"].value == "U1110"
    assert ws["C11"].value == "2026-12-14T00:00:00Z"
    assert ws["C12"].value is False
    assert ws["C13"].value == "NGN"
    assert ws["I3"].value == "ABC-GUID"
    assert ws["I5"].value == "20261214103000.1234560"
    assert [ws[f"B{r}"].value for r in (16, 17)] == ["6066", "6067"]
    assert [ws[f"D{r}"].value for r in (16, 17)] == ["UN1000", "UN1000"]
    assert ws["E17"].value == "Service - fixed price without actuals"
    assert ws["C16"].value == 1


def test_xml_map_parts_kept_and_table_resized():
    with zipfile.ZipFile(BytesIO(make([SoItem("6066"), SoItem("6067")]))) as z:
        names = set(z.namelist())
        assert {"xl/xmlMaps.xml", "xl/tables/tableSingleCells1.xml", "xl/tables/table1.xml"} <= names
        assert 'ref="B15:E17"' in z.read("xl/tables/table1.xml").decode()
        assert "BEx" not in z.read("xl/workbook.xml").decode()


def test_read_back_sales_order_id():
    got = read_sales_order_file(make([SoItem("6005")]))
    assert got["externalReference"] == "UNLBDINV261141"
    assert got["salesOrderId"] is None
