"""Resource and row-number checks for SKU spreadsheet ingestion."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import Workbook
from yihe_api.master_data.customer_spreadsheet import SpreadsheetError, values_from_xlsx
from yihe_api.products.imports import COLUMNS, MAX_IMPORT_ROWS


def workbook_data(rows: int) -> bytes:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Products")
    sheet.append(COLUMNS)
    for i in range(rows):
        sheet.append((f"SKU-{i}",))
    data = BytesIO()
    workbook.save(data)
    return data.getvalue()


def read(data: bytes):
    return values_from_xlsx(
        data,
        max_rows=MAX_IMPORT_ROWS,
        max_columns=len(COLUMNS) + 1,
        reject_external_parts=True,
    )


def test_sku_xlsx_reads_ten_thousand_rows():
    rows = read(workbook_data(MAX_IMPORT_ROWS))
    assert len(rows) == MAX_IMPORT_ROWS + 1
    assert rows[-1] == (10_001, ("SKU-9999",), set())


def test_sku_xlsx_rejects_external_link_part():
    data = BytesIO(workbook_data(0))
    with ZipFile(data, "a") as archive:
        archive.writestr("xl/externalLinks/externalLink1.xml", "<externalLink/>")
    with pytest.raises(SpreadsheetError) as raised:
        read(data.getvalue())
    assert raised.value.issue.row == 1


def test_sku_xlsx_reports_excess_column_at_original_row():
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Products")
    sheet.append(COLUMNS)
    sheet.append(("SKU",))
    sheet.append([None] * (len(COLUMNS) + 2) + ["unexpected"])
    data = BytesIO()
    workbook.save(data)
    with pytest.raises(SpreadsheetError) as raised:
        read(data.getvalue())
    assert raised.value.issue.row == 3
