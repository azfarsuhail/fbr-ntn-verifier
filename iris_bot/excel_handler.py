"""Read the input sheet, append result columns, and checkpoint after every row with resume."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

# Columns the bot adds to a copy of the input sheet.
RESULT_COLUMNS = [
    "Used_Column", "Detected_Type", "Cleaned_ID", "Taxpayer_Name",
    "Business_Name", "ATL_Status", "Verified_On_Date", "PDF_File", "Remarks",
]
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
        df[_DONE] = (df["ATL_Status"].fillna("").ne("") | df["Remarks"].fillna("").str.startswith("Skipped"))
        return df
    df = read_input(input_path)
    for col in RESULT_COLUMNS:
        df[col] = ""
    df[_DONE] = False
    return df


def pending_indexes(df: pd.DataFrame) -> list[int]:
    return [i for i in df.index if not bool(df.at[i, _DONE])]


def record(df: pd.DataFrame, i: int, **values) -> None:
    for col, val in values.items():
        df.at[i, col] = "" if val is None else str(val)
    df.at[i, _DONE] = True


def save(df: pd.DataFrame, out_path: Path) -> None:
    """Atomic checkpoint: write to a temp file then replace, so a crash mid-write can't corrupt output."""
    import os
    tmp = out_path.with_suffix(".tmp.xlsx")
    df.drop(columns=[_DONE], errors="ignore").to_excel(tmp, index=False)
    os.replace(tmp, out_path)
