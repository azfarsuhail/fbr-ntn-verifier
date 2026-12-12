"""Tests for the IRIS bot's non-browser logic. Synthetic identifiers only."""
import pandas as pd
import pytest

from iris_bot import column_selector as cols
from iris_bot import excel_handler as xl
from iris_bot import iris_client as iris
from iris_bot.validator import decide, is_dummy

DUMMY_IDS = {"0000000", "1234567", "9999999999999", "12345678", "1234567890123"}
DUMMY_NAMES = {"n/a", "na", "null", "-", "dummy"}


# ---------------- validator ----------------

@pytest.mark.parametrize("value", ["", "   ", "N/A", "na", "-", "0000000", "9999999999999",
                                   "1111111", "1234567", "00000-0000000-0", "7777777"])
def test_dummy_values_detected(value):
    assert is_dummy(value, DUMMY_IDS, DUMMY_NAMES)


@pytest.mark.parametrize("value", ["3740512345671", "1730112345", "J123456", "0123457"])
def test_real_values_not_dummy(value):
    assert not is_dummy(value, DUMMY_IDS, DUMMY_NAMES)


def test_decide_prefers_ntn_then_falls_back_to_cnic():
    row = {"NTN": "", "CNIC": "37405-1234567-1"}
    d = decide(row, ["NTN", "CNIC"], DUMMY_IDS, DUMMY_NAMES)
    assert d.verify and d.param_type == "CNIC" and d.cleaned_id == "3740512345671" and d.used_column == "CNIC"


def test_decide_uses_ntn_when_present():
    row = {"NTN": "1730112", "CNIC": "37405-1234567-1"}
    d = decide(row, ["NTN", "CNIC"], DUMMY_IDS, DUMMY_NAMES)
    assert d.verify and d.param_type == "NTN" and d.cleaned_id == "1730112" and d.used_column == "NTN"


def test_decide_letter_prefixed_ntn():
    d = decide({"Tax_ID": "J123456-7"}, ["Tax_ID"], DUMMY_IDS, DUMMY_NAMES)
    assert d.verify and d.param_type == "NTN" and d.cleaned_id == "J123456"


def test_decide_skips_when_all_dummy():
    d = decide({"NTN": "0000000", "CNIC": "9999999999999"}, ["NTN", "CNIC"], DUMMY_IDS, DUMMY_NAMES)
    assert not d.verify and "Dummy/Invalid" in d.remarks


def test_decide_skips_when_blank():
    d = decide({"NTN": "", "CNIC": ""}, ["NTN", "CNIC"], DUMMY_IDS, DUMMY_NAMES)
    assert not d.verify and "No identifier" in d.remarks


# ---------------- column_selector ----------------

@pytest.mark.parametrize("raw,iso", [
    ("15/03/2026", "2026-03-15"), ("2026-03-15", "2026-03-15"), ("1-Jul-2025", "2025-07-01"),
    ("03-15-2026", None), ("not a date", None), ("", None), ("15-03-2026", "2026-03-15"),
])
def test_parse_date(raw, iso):
    assert cols.parse_date(raw) == iso


def test_resolve_columns_by_name_and_number():
    df = pd.DataFrame(columns=["NTN", "CNIC", "Date"])
    assert cols.resolve_columns(df, ["NTN", "3"]) == ["NTN", "Date"]
    with pytest.raises(ValueError):
        cols.resolve_columns(df, ["99"])
    with pytest.raises(ValueError):
        cols.resolve_columns(df, ["Nope"])


def test_row_date_fixed_and_column():
    fixed = cols.Selection(id_columns=["NTN"], fixed_date="2026-03-15")
    assert cols.row_date(fixed, {"d": "01/01/2020"}) == "2026-03-15"
    by_col = cols.Selection(id_columns=["NTN"], date_column="d")
    assert cols.row_date(by_col, {"d": "01/07/2025"}) == "2025-07-01"


# ---------------- excel_handler ----------------

def test_checkpoint_and_resume(tmp_path):
    src = tmp_path / "in.xlsx"
    pd.DataFrame({"NTN": ["0123457", "1730112"], "City": ["Lahore", "Karachi"]}).to_excel(src, index=False)
    out = xl.output_path(src, "_verified")

    df = xl.load_or_init(src, out)
    assert xl.pending_indexes(df) == [0, 1]
    xl.record(df, 0, Cleaned_ID="0123457", ATL_Status="Active", Verified_On_Date="2026-03-15")
    xl.save(df, out)
    assert out.exists()

    # resume: row 0 is done, row 1 still pending; leading zero preserved as text
    df2 = xl.load_or_init(src, out)
    assert xl.pending_indexes(df2) == [1]
    assert str(df2.at[0, "Cleaned_ID"]) == "0123457"
    assert str(df2.at[0, "NTN"]) == "0123457"
    assert set(xl.RESULT_COLUMNS) <= set(df2.columns)


def test_skipped_rows_count_as_done_on_resume(tmp_path):
    src = tmp_path / "in.csv"
    src.write_text("NTN\n0000000\n1730112\n", encoding="utf-8")
    out = xl.output_path(src, "_verified")
    df = xl.load_or_init(src, out)
    xl.record(df, 0, Remarks="Skipped - Dummy/Invalid ID")
    xl.save(df, out)
    df2 = xl.load_or_init(src, out)
    assert xl.pending_indexes(df2) == [1]


# ---------------- iris_client pure helpers ----------------

def test_status_mapping():
    assert iris._status_from({"status": "Active"}) == "Active"
    assert iris._status_from({"status": "In-Active"}) == "Inactive"
    assert iris._status_from({"atl status": "Inactive"}) == "Inactive"
    assert iris._status_from({}) == "Unknown"


def test_pdf_html_contains_rows_and_escapes():
    html = iris._pdf_html("Active Taxpayer List (Income Tax)",
                          [("Name", "A & B <Co>"), ("Status", "Active")], not_found=False)
    assert "Federal Board of Revenue" in html and "Printed On" in html
    assert "A &amp; B &lt;Co&gt;" in html and "<Co>" not in html
