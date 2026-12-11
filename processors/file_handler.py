"""Read the user's input file (every cell as text) and find the NTN/CNIC column."""
import io
import re
from pathlib import Path

import pandas as pd

import config
from processors.identifier_validator import normalize

SUPPORTED = (".xlsx", ".xls", ".csv")
_HEADER_HINTS = re.compile(r"ntn|cnic|registration|reg\s*no|tax\s*(no|number|id)|national\s*tax", re.I)


class InputFileError(Exception):
    pass


def read_input(name: str, data: bytes) -> pd.DataFrame:
    """dtype=str everywhere: identifiers are never turned into numbers, so leading zeros survive."""
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED:
        raise InputFileError(f"Unsupported file type '{suffix}'. Upload .xlsx, .xls or .csv")
    try:
        if suffix == ".csv":
            try:
                df = pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False, encoding="utf-8-sig")
            except UnicodeDecodeError:
                df = pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False, encoding="latin-1")
        else:
            df = pd.read_excel(io.BytesIO(data), dtype=str, keep_default_na=False,
                               engine="openpyxl" if suffix == ".xlsx" else "xlrd")
    except Exception as e:
        raise InputFileError(f"Could not read {name}: {e}") from e
    df.columns = [str(c).strip() or f"Column {i + 1}" for i, c in enumerate(df.columns)]
    df = df[~(df == "").all(axis=1)].reset_index(drop=True)  # drop fully blank rows
    if df.empty:
        raise InputFileError("The file has no data rows")
    if len(df) > config.MAX_INPUT_RECORDS:
        raise InputFileError(f"The file has {len(df):,} rows; the limit is {config.MAX_INPUT_RECORDS:,}")
    return df


def rank_identifier_columns(df: pd.DataFrame) -> list[tuple[str, float]]:
    """Score each column by the share of values that are valid NTN/CNIC, plus a bonus for a telling header."""
    scores = []
    for col in df.columns:
        values = [v for v in df[col].head(200) if str(v).strip()]
        valid = sum(normalize(v).valid for v in values) / len(values) if values else 0.0
        bonus = 0.25 if _HEADER_HINTS.search(col) else 0.0
        scores.append((col, round(valid + bonus, 3)))
    return sorted(scores, key=lambda s: -s[1])


def detect_identifier_column(df: pd.DataFrame) -> str:
    return rank_identifier_columns(df)[0][0]
