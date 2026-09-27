import pandas as pd
from openpyxl import Workbook

from cpfr.data import fetch


def test_convert_reads_header_on_second_row_and_snake_cases(tmp_path):
    wb = Workbook()
    wb.active.title = "Glossary"
    sheets = {
        "dh Store Lookup": [["STORE_ID", "SEG_VALUE_NAME"], [389, "VALUE"]],
        "dh Products Lookup": [["UPC", "MANUFACTURER"], [1, "KELLOGG"]],
        "dh Transaction Data": [["WEEK_END_DATE", "UNITS"], ["2009-01-14", 5]],
    }
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        ws.append([None])  # the source file leaves the first row blank
        for r in rows:
            ws.append(r)
    xlsx = tmp_path / "src.xlsx"
    wb.save(xlsx)

    fetch.convert(xlsx, tmp_path / "raw")

    assert list(pd.read_parquet(tmp_path / "raw/stores.parquet").columns) == ["store_id", "seg_value_name"]
    assert pd.read_parquet(tmp_path / "raw/products.parquet").manufacturer.item() == "KELLOGG"
    tx = pd.read_parquet(tmp_path / "raw/transactions.parquet")
    assert pd.api.types.is_datetime64_any_dtype(tx.week_end_date)
