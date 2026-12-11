"""Shared fixtures. All identifiers and names are synthetic: never put real taxpayer data in tests."""
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database.db import connect  # noqa: E402
from database.models import DatasetType  # noqa: E402
from services import dataset_manager  # noqa: E402

# Synthetic identifiers
NTN_CO = "9000001"            # company on both lists
NTN_IND = "9000002"           # individual listed as "NTN / CNIC"
CNIC_IND = "9100000000021"
CNIC_ONLY = "9100000000035"   # individual listed by CNIC only on IT ATL
NTN_ST_ONLY = "9000004"       # only on Sales Tax ATL
NTN_ZERO = "0900005"          # leading zero
NTN_ABSENT = "9000009"
NTN_LETTER = "J900007"       # FBR NTNs may start with a letter


def write_it_atl(path: Path) -> Path:
    """Mimics ATL_IT.xlsx: several sheets, SR_NO | NTN | NAME | BUSINESS_NAME, mixed identifier forms."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Part1"
    ws.append(["SR_NO", "NTN", "NAME", "BUSINESS_NAME"])
    ws.append(["1", f"{NTN_CO}-3", "SYNTHETIC CO LTD", "SYNTHETIC CO LTD"])
    ws.append(["2", f"{NTN_IND} / {CNIC_IND}", "TEST PERSON ONE", "ONE TRADERS"])
    ws2 = wb.create_sheet("Part2")
    ws2.append(["SR_NO", "NTN", "NAME", "BUSINESS_NAME"])
    ws2.append(["3", CNIC_ONLY, "TEST PERSON TWO", None])
    ws2.append(["4", f"{NTN_ZERO}-1", "ZERO LEADING AOP", "ZERO AOP"])
    ws2.append(["5", "9000006 / AB1234567", "FOREIGN TEST", ""])
    ws2.append(["6", f"{NTN_LETTER}-2", "LETTER NTN CO", "LETTER CO"])
    wb.save(path)
    return path


def write_st_atl(path: Path) -> Path:
    """Mimics ATL_ST.xlsx: SR | NTN | CNIC | NAME | BUSINESSNAME."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Part1"
    ws.append(["SR", "NTN", "CNIC", "NAME", "BUSINESSNAME"])
    ws.append(["1", NTN_CO, None, "SYNTHETIC CO LTD", "SYNTHETIC CO LTD"])
    ws.append(["2", NTN_ST_ONLY, "9100000000049", "TEST PERSON THREE", "THREE STORE"])
    ws.append(["3", NTN_LETTER, None, "LETTER NTN CO", "LETTER CO"])
    wb.save(path)
    return path


@pytest.fixture
def conn(tmp_path, monkeypatch):
    for t in DatasetType:
        d = tmp_path / t.value
        d.mkdir()
        monkeypatch.setitem(dataset_manager.SOURCES[t], "dir", d)
    c = connect(tmp_path / "test.db")
    yield c
    c.close()


@pytest.fixture
def loaded(conn, tmp_path):
    """DB with both synthetic ATLs imported."""
    for t, writer in ((DatasetType.INCOME_TAX_ATL, write_it_atl), (DatasetType.SALES_TAX_ATL, write_st_atl)):
        f = writer(tmp_path / f"{t.value}.xlsx")
        dataset_manager.import_manual(conn, t, f.name, f.read_bytes(), "2026-12-01")
    return conn
