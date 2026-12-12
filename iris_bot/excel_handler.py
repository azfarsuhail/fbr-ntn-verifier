"""Read the input sheet, append result columns, and checkpoint after every row with resume."""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

# Only our own generated evidence paths may become clickable links — never an arbitrary value an uploaded
# sheet carried in a PDF column (which could be a file://, UNC \\host\share, or http:// link).
_SAFE_PDF_LINK = re.compile(r"pdfs/(atl|profile)/[A-Za-z0-9_.\-]+\.pdf")

# Columns the bot adds to a copy of the input sheet. Dynamic Profile_<extra> columns (from the "any extra
# label" fallback) are created on the fly by record() and appended after these.
RESULT_COLUMNS = [
    "Used_Column", "Detected_Type", "Cleaned_ID",
    # Active Taxpayer List (Income Tax)
    "Registration_No", "Taxpayer_Name", "Business_Name", "ATL_Status", "Verified_On_Date",
    "Filing_Status_Checking_Date", "ATL_PDF",
    # Taxpayer Profile Inquiry
    "Profile_Registration_No", "Profile_Reference_No", "Profile_Name", "Profile_Category",
    "Profile_PP_REG_INC_No", "Profile_Email", "Profile_Cell", "Profile_Address", "Profile_Registered_On",
    "Profile_Tax_Office", "Profile_Registration_Status", "Profile_Registered_For_Sales_Tax", "Profile_STRN",
    "Profile_Branches_Count", "Profile_Business_Names", "Profile_Business_Addresses",
    "Profile_Principal_Activities", "Profile_All_Branches", "Profile_PDF",
    # meta
    "Remarks", "Verified_At",
]
HYPERLINK_COLUMNS = ("ATL_PDF", "Profile_PDF")  # rendered as clickable blue links on download
_DONE = "__iris_done"  # internal flag column, dropped on save


def read_input(path: str | Path) -> pd.DataFrame:
    """Every cell as text, so NTNs/CNICs keep leading zeros and don't become floats."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        try:
            df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        except UnicodeDecodeError:
            df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="latin-1")
    else:
        df = pd.read_excel(path, dtype=str, keep_default_na=False)
    df.columns = [str(c).strip() or f"Column {i + 1}" for i, c in enumerate(df.columns)]
    return df.reset_index(drop=True)


def output_path(input_path: str | Path, suffix: str) -> Path:
    p = Path(input_path)
    return p.with_name(f"{p.stem}{suffix}.xlsx")


def load_or_init(input_path: str | Path, out_path: Path) -> pd.DataFrame:
    """Resume from a prior output if present (so finished rows are not re-verified); else start fresh."""
    if out_path.exists():
        df = pd.read_excel(out_path, dtype=str, keep_default_na=False)
        for col in RESULT_COLUMNS:
            if col not in df.columns:
                df[col] = ""
        # A row is done once record() stamped Verified_At — robust even for a Profile-only run (ATL_Status
        # stays empty then). The Skipped fallback covers files written before Verified_At existed.
        df[_DONE] = (df["Verified_At"].fillna("").ne("") | df["Remarks"].fillna("").str.startswith("Skipped"))
        return df
    df = read_input(input_path)
    for col in RESULT_COLUMNS:
        df[col] = ""
    df[_DONE] = False
    return df


def pending_indexes(df: pd.DataFrame) -> list[int]:
    return [i for i in df.index if not bool(df.at[i, _DONE])]


def record(df: pd.DataFrame, i: int, **values) -> None:
    from datetime import datetime
    for col, val in values.items():
        if col not in df.columns:            # dynamic Profile_<extra> labels FBR may add
            df[col] = ""
        df.at[i, col] = "" if val is None else str(val)
    for meta, blank in (("Verified_At", ""), (_DONE, False)):
        if meta not in df.columns:
            df[meta] = blank
    df.at[i, "Verified_At"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    df.at[i, _DONE] = True


def save(df: pd.DataFrame, out_path: Path) -> None:
    """Atomic checkpoint: write to a temp file then replace, so a crash mid-write can't corrupt output."""
    import os
    tmp = out_path.with_suffix(".tmp.xlsx")
    df.drop(columns=[_DONE], errors="ignore").to_excel(tmp, index=False)
    os.replace(tmp, out_path)


def with_hyperlinks(out_path: Path) -> bytes:
    """Return the workbook's bytes with the PDF columns turned into clickable blue hyperlinks. The targets
    are archive-relative ("pdfs/atl/...", "pdfs/profile/...") so links work inside the downloaded ZIP where
    the sheet sits next to the pdfs/ folder."""
    import io
    from openpyxl import load_workbook
    wb = load_workbook(out_path)
    ws = wb.active
    header = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    for name in HYPERLINK_COLUMNS:
        col = header.get(name)
        if not col:
            continue
        for r in range(2, ws.max_row + 1):
            cell = ws.cell(r, col)
            target = (cell.value or "").strip() if isinstance(cell.value, str) else ""
            if target and _SAFE_PDF_LINK.fullmatch(target):   # ignore anything that isn't our own PDF path
                cell.hyperlink = target
                cell.style = "Hyperlink"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
