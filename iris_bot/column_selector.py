"""Interactive (or CLI-driven) choice of ID column(s) and the verification date."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y", "%m/%d/%Y", "%d-%b-%Y", "%d %b %Y")


@dataclass
class Selection:
    id_columns: list[str] = field(default_factory=list)   # priority order
    date_column: str | None = None                        # column holding per-row dates
    fixed_date: str | None = None                         # single ISO date for all rows
    do_atl: bool = True                                   # run Active Taxpayer List (Income Tax)
    do_profile: bool = True                               # run Taxpayer Profile Inquiry


def preview_columns(df: pd.DataFrame, rows: int = 2) -> list[tuple[int, str, list[str]]]:
    out = []
    for i, col in enumerate(df.columns, 1):
        sample = [str(v) for v in df[col].head(rows).tolist()]
        out.append((i, col, sample))
    return out


def print_columns(df: pd.DataFrame) -> None:
    print("\nColumns in the sheet:")
    for i, col, sample in preview_columns(df):
        preview = " | ".join(s[:22] for s in sample)
        print(f"  [{i:>2}] {col:<28} e.g. {preview}")


def parse_date(value: str) -> str | None:
    """Return ISO yyyy-mm-dd for the IRIS date input, or None if unparseable."""
    s = (value or "").strip()
    if not s:
        return None
    # pandas reads real Excel date cells (dtype=str) as "YYYY-MM-DD HH:MM:SS"; drop the time tail.
    s = re.sub(r"[ T]\d{2}:\d{2}:\d{2}(\.\d+)?$", "", s)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    # Excel serial date (e.g. 45658) stored as text
    if re.fullmatch(r"\d{5}", s):
        try:
            return (date(1899, 12, 30) + pd.to_timedelta(int(s), unit="D")).date().isoformat()
        except Exception:
            return None
    return None


def resolve_columns(df: pd.DataFrame, names_or_numbers: list[str]) -> list[str]:
    """Accept either header names or 1-based column numbers from the preview."""
    cols = list(df.columns)
    resolved = []
    for token in names_or_numbers:
        token = token.strip()
        if token.isdigit():
            idx = int(token) - 1
            if not 0 <= idx < len(cols):
                raise ValueError(f"Column number {token} is out of range (1-{len(cols)})")
            resolved.append(cols[idx])
        elif token in cols:
            resolved.append(token)
        else:
            raise ValueError(f"No column named '{token}'. Use a name or a number from the list.")
    return resolved


def from_cli(df: pd.DataFrame, id_cols: list[str] | None, date_col: str | None,
             fixed_date: str | None) -> Selection | None:
    """Build a Selection from CLI flags; return None if the flags don't fully specify it."""
    if not id_cols:
        return None
    sel = Selection(id_columns=resolve_columns(df, id_cols))
    if fixed_date:
        iso = parse_date(fixed_date)
        if not iso:
            raise ValueError(f"--date '{fixed_date}' is not a date I understand (use DD/MM/YYYY)")
        sel.fixed_date = iso
    elif date_col:
        sel.date_column = resolve_columns(df, [date_col])[0]
    else:
        return None
    return sel


def interactive(df: pd.DataFrame) -> Selection:
    print_columns(df)
    print("\nPick the ID column(s) in priority order.")
    print("  One column (e.g. a mixed Tax_ID), or two for fallback: NTN first, then CNIC.")
    raw = input("  ID column name(s) or number(s), space-separated: ").strip()
    id_columns = resolve_columns(df, raw.split())
    if not id_columns:
        raise ValueError("At least one ID column is required")

    print("\nDate to check each taxpayer's ATL status on.")
    print("  Enter a column name/number to use the sheet's date, or type a single date as DD/MM/YYYY.")
    raw = input("  Date column or fixed date: ").strip()
    iso = parse_date(raw)
    if iso:
        return Selection(id_columns=id_columns, fixed_date=iso)
    date_column = resolve_columns(df, [raw])[0]
    return Selection(id_columns=id_columns, date_column=date_column)


def row_date(sel: Selection, row: dict) -> str | None:
    if sel.fixed_date:
        return sel.fixed_date
    if sel.date_column:
        return parse_date(str(row.get(sel.date_column, "")))
    return None
