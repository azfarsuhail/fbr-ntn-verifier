"""Income Tax Active Taxpayer List (ATL_IT.xlsx).

Observed official layout (Dec 2026): sheets Part1..PartN, header SR_NO | NTN | NAME | BUSINESS_NAME.
The NTN column mixes several forms:  1234567-8 | A123456-7 | 3520212345671 (CNIC) | 1234567 / 3520212345671 |
1234567 / AB1234567.  NTNs are 7 characters and ~35% start with a letter (A-K, Z, ...) followed by 6 digits.
Each row is indexed under every NTN/CNIC it contains, typed separately so an NTN never matches a CNIC.
"""
import re
from collections.abc import Iterator

from database.models import AtlEntry, DatasetType, IdType

DATASET_TYPE = DatasetType.INCOME_TAX_ATL
REQUIRED_COLUMNS = {"NTN"}
ID_COLUMNS = ("NTN", "REGISTRATIONNO", "NTNCNIC", "CNIC")
_NTN = re.compile(r"^([A-Z0-9]\d{6})(-\d?)?$")
_CNIC = re.compile(r"^\d{13}$")


def split_ids(*values) -> tuple[str, str]:
    """Return (ntn, cnic) found in FBR-formatted cells; passports and other numbers are ignored."""
    ntn = cnic = ""
    for value in values:
        for part in str(value or "").upper().split("/"):
            part = part.strip()
            if m := _NTN.match(part):
                ntn = ntn or m.group(1)
            elif _CNIC.match(part.replace("-", "")):
                cnic = cnic or part.replace("-", "")
    return ntn, cnic


def entries_from_row(row: dict) -> Iterator[AtlEntry]:
    ntn, cnic = split_ids(*(row.get(c) for c in ID_COLUMNS))
    name = str(row.get("NAME") or "").strip()
    business = str(row.get("BUSINESSNAME") or "").strip()
    if ntn:
        yield AtlEntry(id_type=IdType.NTN, identifier=ntn, name=name, business_name=business, linked_cnic=cnic)
    if cnic:
        yield AtlEntry(id_type=IdType.CNIC, identifier=cnic, name=name, business_name=business, linked_cnic=cnic)
