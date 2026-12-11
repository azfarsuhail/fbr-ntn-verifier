import io

import openpyxl
import pandas as pd

from conftest import NTN_ABSENT, NTN_CO, NTN_ZERO
from processors import export_handler
from services.verification_service import Options, run

SHEETS = ["All Results", "Summary Statistics", "Invalid Identifiers", "Duplicate Identifiers",
          "Pending Verification", "Processing Errors"]


def _result(conn):
    df = pd.DataFrame({"ntn": [NTN_CO, NTN_ZERO, NTN_ABSENT, "oops", NTN_CO]})
    return run(conn, df, "ntn", "in.csv", Options())


def test_excel_report(loaded):
    res = _result(loaded)
    wb = openpyxl.load_workbook(io.BytesIO(export_handler.build_excel(res.rows, res.stats, [])))
    assert wb.sheetnames == SHEETS
    ws = wb["All Results"]
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref
    headers = [c.value for c in ws[1]]
    assert "Income Tax ATL Status" in headers and "Last Verified" in headers and "Data Source" in headers
    ids = [ws.cell(row=r, column=headers.index("NTN / CNIC") + 1).value for r in range(2, ws.max_row + 1)]
    assert NTN_ZERO in ids  # stored as text, leading zero intact
    assert ws.conditional_formatting  # status colouring present
    assert wb["Invalid Identifiers"].max_row == 2
    assert wb["Duplicate Identifiers"].max_row == 3


def test_csv_report(loaded):
    res = _result(loaded)
    df = pd.read_csv(io.BytesIO(export_handler.build_csv(res.rows)), dtype=str, encoding="utf-8-sig",
                     keep_default_na=False)
    assert len(df) == 5
    assert df.loc[1, "NTN / CNIC"] == NTN_ZERO
    assert set(df["Income Tax ATL Status"]) == {"Active", "Not Found", "Unknown"}


def test_errors_sheet_without_datasets(conn):
    res = _result(conn)
    wb = openpyxl.load_workbook(io.BytesIO(export_handler.build_excel(res.rows, res.stats, [])))
    assert wb["Processing Errors"].max_row == 5  # 4 valid rows, all lacking datasets


def test_formula_injection_is_defused(loaded):
    df = pd.DataFrame({"ntn": ['=HYPERLINK("http://x","click")', "@SUM(A1)", NTN_CO]})
    res = run(loaded, df, "ntn", "in.csv", Options())
    ws = openpyxl.load_workbook(io.BytesIO(export_handler.build_excel(res.rows, res.stats, [])))["All Results"]
    values = [ws.cell(row=r, column=2).value for r in range(2, ws.max_row + 1)]
    assert values[0].startswith("'=") and values[1].startswith("'@")
    assert all(ws.cell(row=r, column=2).data_type == "s" for r in range(2, ws.max_row + 1))
    assert b"'=HYPERLINK" in export_handler.build_csv(res.rows)


def test_escape_markdown_neutralises_links_images_and_shortcodes():
    from processors.export_handler import escape_markdown
    out = escape_markdown('![x](http://evil/?d=1) [a](b) <img> :material/home: $x$ **b**')
    for raw in ("![", "](", "<img>", "$x$", "**"):
        assert raw not in out
    assert "\\:material/home\\:" in out  # shortcode colons escaped, so no icon is rendered
    assert escape_markdown(None) == "" and escape_markdown("M/S ALI TRADERS") == "M/S ALI TRADERS"
