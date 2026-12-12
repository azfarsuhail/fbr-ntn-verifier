"""Decide, for one row, which identifier to verify on IRIS and as what type.

Reuses the web app's normalizer (processors/identifier_validator) so NTN/CNIC rules — including
letter-prefixed NTNs — stay identical across the project, then adds dummy/placeholder filtering.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from processors.identifier_validator import normalize  # repo-root on sys.path (see main.py)
from database.models import IdType


@dataclass
class Decision:
    verify: bool                 # False => skip, don't open IRIS
    param_type: str = ""         # "NTN" or "CNIC" (IRIS Parameter Type)
    cleaned_id: str = ""         # normalized identifier to type into Registration No.
    used_column: str = ""        # which input column the value came from
    remarks: str = ""


_SEPARATORS = re.compile(r"[\s\-./_]")
_SEQUENTIAL = {"1234567", "12345678", "1234567890123", "123456789012", "0123456789"}


def is_dummy(value: str, dummy_ids: set[str], dummy_names: set[str]) -> bool:
    """A placeholder, not a real taxpayer ID. Strips only separators, never letters, so a real
    letter-prefixed NTN like J123456 is never mistaken for the numeric dummy 1234567."""
    s = (value or "").strip()
    if not s or s.lower() in dummy_names:
        return True
    cleaned = _SEPARATORS.sub("", s)      # keep letters; drop spaces/hyphens/dots/slashes
    if not cleaned:
        return True
    if cleaned in dummy_ids:
        return True
    if cleaned.isdigit():                 # numeric-only placeholder rules
        if len(set(cleaned)) == 1:        # 0000000, 9999999999999, ...
            return True
        if cleaned in _SEQUENTIAL:
            return True
    return False


def decide(row: dict, id_columns: list[str], dummy_ids: set[str], dummy_names: set[str]) -> Decision:
    """id_columns is in priority order: the first non-dummy, valid identifier wins."""
    saw_value = False
    for col in id_columns:
        raw = row.get(col)
        raw = "" if raw is None else str(raw).strip()
        if not raw:
            continue
        saw_value = True
        if is_dummy(raw, dummy_ids, dummy_names):
            continue
        parsed = normalize(raw)
        if parsed.valid and parsed.id_type in (IdType.NTN, IdType.CNIC):
            note = parsed.note
            return Decision(True, parsed.id_type.value, parsed.normalized, col, note)
    reason = "Skipped - Dummy/Invalid ID" if saw_value else "Skipped - No identifier in selected column(s)"
    return Decision(False, remarks=reason)
