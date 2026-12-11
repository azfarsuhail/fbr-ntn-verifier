"""Master Report.xlsx (6 formatted sheets) and Master Report.csv."""
import io
import re
from datetime import datetime

import pandas as pd
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from database.models import REPORT_COLUMNS, AtlStatus, ProfileStatus, ResultRow

GREEN, RED, AMBER, GREY = "C6EFCE", "FFC7CE", "FFEB9C", "E7E6E6"
STATUS_COLORS = {
    "Active": GREEN, "Registered": GREEN, "Verified": GREEN,
    "Inactive": RED, "Not Registered": RED, "Failed": RED,
    "Not Found": AMBER, "Pending": AMBER,
    "Unknown": GREY,
}
STATUS_HEADERS = ["Income Tax ATL Status", "Sales Tax Registration", "Sales Tax ATL Status", "Profile Verification"]


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _defuse(v):
    """Input values and FBR names are untrusted: stop Excel/openpyxl from treating them as formulas."""
    return "'" + v if isinstance(v, str) and v.startswith(_FORMULA_START) else v


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~:$])")


def escape_markdown(v) -> str:
    """For untrusted text shown via Streamlit markdown: no links, images (which would fetch external URLs),
    HTML, emoji/icon shortcodes or LaTeX can be injected; every special character is shown literally."""
    return _MD_SPECIAL.sub(r"\\\1", "" if v is None else str(v))


def to_dataframe(rows: list[ResultRow]) -> pd.DataFrame:
    df = pd.DataFrame([r.model_dump(mode="json") for r in rows])
    if df.empty:
        return pd.DataFrame(columns=list(REPORT_COLUMNS.values()))
    df = df[list(REPORT_COLUMNS)].rename(columns=REPORT_COLUMNS).astype({"NTN / CNIC": str, "Input Value": str})
    return df.map(_defuse)


def build_csv(rows: list[ResultRow]) -> bytes:
    return to_dataframe(rows).to_csv(index=False).encode("utf-8-sig")  # BOM so Excel shows Urdu/accents right


def build_excel(rows: list[ResultRow], stats: dict, datasets: list[dict] | None = None) -> bytes:
    df = to_dataframe(rows)
    valid = [r for r in rows if r.is_valid]
    dup_ids = {r.identifier for r in rows if r.is_duplicate}
    sheets = {
        "All Results": df,
        "Summary Statistics": _summary(stats, datasets or []),
        "Invalid Identifiers": to_dataframe([r for r in rows if not r.is_valid]),
        "Duplicate Identifiers": to_dataframe([r for r in valid if r.identifier in dup_ids]),
        "Pending Verification": to_dataframe([r for r in valid if r.profile_status == ProfileStatus.PENDING
                                              or AtlStatus.UNKNOWN in (r.income_tax_atl_status,
                                                                       r.sales_tax_atl_status)]),
        "Processing Errors": to_dataframe([r for r in rows if r.error]),
    }
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, frame in sheets.items():
            frame.to_excel(xw, sheet_name=name, index=False)
            _format(xw.book[name], frame)
    return buf.getvalue()


def _summary(stats: dict, datasets: list[dict]) -> pd.DataFrame:
    items = [("Report generated", datetime.now().strftime("%Y-%m-%d %H:%M"))]
    items += [(k, v) for k, v in stats.items()]
    for d in datasets:
        items.append((f"Dataset: {d['dataset_type']}",
                      f"published {d['effective_date']}, downloaded {d['downloaded_at']}, "
                      f"{d['record_count'] or 0:,} identifiers, source {d['source_url']}, sha256 {d['checksum'][:16]}..."))
    items.append(("Note", "Unknown = not checked or check impossible; Not Found = checked against the official "
                          "list and absent. Sales tax registration is only set from a human-verified IRIS profile."))
    return pd.DataFrame(items, columns=["Metric", "Value"])


def _format(ws, frame: pd.DataFrame) -> None:
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions
    for i, col in enumerate(frame.columns, start=1):
        longest = max([len(str(col))] + [len(str(v)) for v in frame[col].head(500)])
        ws.column_dimensions[get_column_letter(i)].width = min(max(longest + 2, 10), 60)
        if col in ("NTN / CNIC", "Input Value"):
            for (cell,) in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                cell.number_format = "@"  # keep identifiers as text in Excel
        if col in STATUS_HEADERS and ws.max_row > 1:
            rng = f"{get_column_letter(i)}2:{get_column_letter(i)}{ws.max_row}"
            for value, color in STATUS_COLORS.items():
                ws.conditional_formatting.add(
                    rng, CellIsRule(operator="equal", formula=[f'"{value}"'], fill=PatternFill("solid", bgColor=color)))
