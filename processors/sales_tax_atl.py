"""Sales Tax Active Taxpayer List (ATL_ST.xlsx).

Observed official layout (Dec 2026): sheets Part1..PartN, header SR | NTN | CNIC | NAME | BUSINESSNAME.
The list carries no STRN and says nothing about registration validity, so it is used only for
Sales Tax ATL status; sales tax registration is never inferred from it.
"""
from collections.abc import Iterator

from database.models import AtlEntry, DatasetType, IdType
from processors.income_tax_atl import split_ids

DATASET_TYPE = DatasetType.SALES_TAX_ATL
REQUIRED_COLUMNS = {"NTN"}


def entries_from_row(row: dict) -> Iterator[AtlEntry]:
    ntn, _ = split_ids(row.get("NTN"))
    _, cnic = split_ids(row.get("CNIC"))
    name = str(row.get("NAME") or "").strip()
    business = str(row.get("BUSINESSNAME") or "").strip()
    if ntn:
        yield AtlEntry(id_type=IdType.NTN, identifier=ntn, name=name, business_name=business, linked_cnic=cnic)
    if cnic:
        yield AtlEntry(id_type=IdType.CNIC, identifier=cnic, name=name, business_name=business, linked_cnic=cnic)
