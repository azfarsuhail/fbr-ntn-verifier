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
    ("2026-03-31 00:00:00", "2026-03-31"),  # pandas read_excel(dtype=str) stringifies Excel dates like this
    ("2026-03-31T09:15:00", "2026-03-31"), ("31 Mar 2026", "2026-03-31"),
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
    assert iris._status_text("Active") == "Active"
    assert iris._status_text("In-Active") == "Inactive"
    assert iris._status_text("Inactive") == "Inactive"
    assert iris._status_text("") == "Unknown"


# IRIS 2.0 renders the result as label:value pairs (values on the next line), not a <table>.
_CARD = ("Registration No:\n4520287318501\nName:\nFIDA HUSSAIN\nBusiness Name:\nSHINING ENTERPRISES\n"
         "Filing Status:\nActive\nFiling Status Checking Date:\n15,May,2026")


def test_parse_fields_pulls_all_five():
    f = iris._parse_fields(_CARD)
    assert f == {"registration_no": "4520287318501", "name": "FIDA HUSSAIN",
                 "business_name": "SHINING ENTERPRISES", "filing_status": "Active",
                 "checking_date": "15,May,2026"}


def test_parse_fields_inline_and_business_not_swallowed_by_name():
    f = iris._parse_fields("Registration No: 123  Name: ALI  Business Name: ACME  Filing Status: Inactive")
    assert f["name"] == "ALI" and f["business_name"] == "ACME" and f["registration_no"] == "123"
    assert f["filing_status"] == "Inactive"


def test_read_result_from_card_text():
    r = iris._read_result(_CARD, [])
    assert r.raw_ok and r.status == "Active" and r.registration_no == "4520287318501"
    assert r.business_name == "SHINING ENTERPRISES" and r.checking_date == "15,May,2026"
    assert ("Business Name", "SHINING ENTERPRISES") in r.rows   # feeds the evidence PDF


def test_read_result_no_record_and_empty():
    assert iris._read_result("No record exists", []).status == "Not Found"
    assert iris._read_result("", []).status == "Error"


def test_pdf_html_contains_rows_and_escapes():
    html = iris._pdf_html("Active Taxpayer List (Income Tax)",
                          [("Name", "A & B <Co>"), ("Status", "Active")], not_found=False)
    assert "Federal Board of Revenue" in html and "Printed On" in html
    assert "A &amp; B &lt;Co&gt;" in html and "<Co>" not in html


# ---------------- Taxpayer Profile Inquiry ----------------

# IRIS renders the profile card as label:value (values on the next line); here as the JS reader returns it.
_PROFILE_CARD = (
    "Registration No\n1234567\nReference No\nR-99\nName\nALI KHAN\nCategory\nIndividual\n"
    "PP/REG/INC No\nP-1\nEmail\na@b.com\nCell\n03001234567\nAddress\nStreet 1, Lahore\n"
    "Registered On\n01-Jan-2020\nTax Office\nRTO Lahore\nRegistration Status\nActive"
)


def test_parse_profile_from_text_and_branches():
    data = {"text": _PROFILE_CARD, "pairs": [], "found": True,
            "branches": [["1", "ACME", "Addr A", "Trading"], ["2", "BETA", "Addr B", "Manufacturing"]]}
    r = iris._parse_profile(data)
    assert r.raw_ok and r.status == "Active"
    assert r.fields["Profile_Registration_No"] == "1234567"
    assert r.fields["Profile_Reference_No"] == "R-99"
    assert r.fields["Profile_Name"] == "ALI KHAN"
    assert r.fields["Profile_Category"] == "Individual"
    assert r.fields["Profile_Email"] == "a@b.com"
    assert r.fields["Profile_Tax_Office"] == "RTO Lahore"
    assert r.fields["Profile_Registration_Status"] == "Active"
    assert r.fields["Profile_Branches_Count"] == "2"
    assert r.fields["Profile_Business_Names"] == "ACME | BETA"
    assert r.fields["Profile_Principal_Activities"] == "Trading | Manufacturing"
    assert r.fields["Profile_All_Branches"].startswith("1) ACME — Addr A — Trading")


def test_parse_profile_dom_pairs_with_dynamic_fallback():
    pairs = [["Registration No", "7654321"], ["Name", "SARA"], ["Category", "Company"],
             ["New Mystery Field", "XYZ"]]
    r = iris._parse_profile({"text": "Reference No / Category", "pairs": pairs, "branches": [], "found": True})
    assert r.fields["Profile_Registration_No"] == "7654321"
    assert r.fields["Profile_Name"] == "SARA"
    assert r.fields["Profile_New_Mystery_Field"] == "XYZ"   # any extra label captured dynamically


def test_parse_profile_not_found_and_empty():
    assert iris._parse_profile({"text": "No record exists", "pairs": [], "branches": [], "found": False}).status == "Not Found"
    assert iris._parse_profile({"text": "", "pairs": [], "branches": [], "found": False}).status == "Error"


# ---------------- excel: dynamic columns + clickable PDF hyperlinks ----------------

def test_record_creates_dynamic_columns_and_stamps_verified_at():
    df = pd.DataFrame({"Cleaned_ID": ["1"]})
    xl.record(df, 0, Cleaned_ID="1", Profile_New_Mystery_Field="val")
    assert df.at[0, "Profile_New_Mystery_Field"] == "val"
    assert df.at[0, "Verified_At"] != ""


def test_with_hyperlinks_makes_pdf_cells_clickable(tmp_path):
    import io
    from openpyxl import load_workbook
    out = tmp_path / "o.xlsx"
    pd.DataFrame({"Cleaned_ID": ["123"], "ATL_PDF": ["pdfs/atl/0001_123_2026-01-01_Active.pdf"],
                  "Profile_PDF": [""], "Verified_At": ["x"]}).to_excel(out, index=False)
    wb = load_workbook(io.BytesIO(xl.with_hyperlinks(out)))
    ws = wb.active
    header = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    atl = ws.cell(2, header["ATL_PDF"])
    assert atl.hyperlink is not None and atl.hyperlink.target.endswith("Active.pdf")
    assert atl.style == "Hyperlink"
    assert ws.cell(2, header["Profile_PDF"]).hyperlink is None   # empty cell stays plain


def test_parse_profile_real_layout_pairs_and_branches():
    # Mirrors the live Taxpayer Profile Inquiry card (M/S Epsilon Technologies, NTN F240076).
    addr = 'Plot # D 234, Federal "B" Area, Block 04, Karachi Central Gulberg Town'
    pairs = [
        ["Registration No", "F240076"], ["Reference No", "F240076-1"],
        ["Registered for Sales Tax", "No"], ["Name", "M/S Epsilon Technologies"],
        ["Category", "Firm"], ["PP/REG/INC No.", "SN/2024-25/0546"],
        ["Email", "ali****an2***@hotmail.com"], ["Cell", "00923**251**69"],
        ["Address", addr], ["Registered On", "17-OCT-2024"],
        ["Tax Office", "RTO-II KARACHI"], ["Registration Status", "Income Tax: Active"],
    ]
    branches = [
        ["1", "M/S Epsilon Technologies", addr, "711000-Professional, scientific and technical activities"],
        ["2", "M/S Epsilon Technologies", addr, "431200-Construction/Demolition and site preparation"],
        ["6", "M/S Epsilon Technologies", addr, "741000-Specialized design activities"],
    ]
    r = iris._parse_profile({"text": "Reference No Category", "pairs": pairs, "branches": branches, "found": True})
    f = r.fields
    assert f["Profile_Registration_No"] == "F240076"
    assert f["Profile_Reference_No"] == "F240076-1"
    assert f["Profile_Registered_For_Sales_Tax"] == "No"
    assert f["Profile_Name"] == "M/S Epsilon Technologies"
    assert f["Profile_Category"] == "Firm"
    assert f["Profile_PP_REG_INC_No"] == "SN/2024-25/0546"       # trailing-dot label mapped to known slug
    assert f["Profile_Address"] == addr                           # full address, not truncated at a line break
    assert f["Profile_Registered_On"] == "17-OCT-2024"
    assert f["Profile_Tax_Office"] == "RTO-II KARACHI"
    assert f["Profile_Registration_Status"] == "Income Tax: Active"
    assert r.status == "Income Tax: Active"
    assert f["Profile_Branches_Count"] == "3"
    assert "711000" in f["Profile_Principal_Activities"] and "741000" in f["Profile_Principal_Activities"]
    assert f["Profile_Business_Names"] == "M/S Epsilon Technologies | M/S Epsilon Technologies | M/S Epsilon Technologies"


def test_parse_labeled_collapses_multiline_address():
    # The text fallback must keep a wrapped address whole (not stop at the first line break).
    text = "Address\nPlot # D 234, Federal B Area,\nKarachi\nRegistered On\n17-OCT-2024"
    got = iris._parse_labeled(text, iris._PROFILE_LABELS)
    assert got["Registered_On"] == "17-OCT-2024"
    assert got["Address"] == "Plot # D 234, Federal B Area, Karachi"


def test_with_hyperlinks_refuses_injected_link_values(tmp_path):
    # An uploaded sheet could carry a hostile value in a PDF column; only our own pdfs/ paths may be linked.
    import io
    from openpyxl import load_workbook
    out = tmp_path / "evil.xlsx"
    pd.DataFrame({
        "Cleaned_ID": ["1", "2", "3"],
        "ATL_PDF": ["pdfs/atl/0001_1_2026-01-01_Active.pdf",   # safe -> linked
                    r"\\attacker\share\pwn.pdf",                 # UNC -> rejected
                    "file:///C:/Windows/System32/calc.exe"],     # file:// -> rejected
        "Profile_PDF": ["http://evil.example/x.pdf", "", ""],    # http -> rejected
        "Verified_At": ["x", "x", "x"],
    }).to_excel(out, index=False)
    ws = load_workbook(io.BytesIO(xl.with_hyperlinks(out))).active
    h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    assert ws.cell(2, h["ATL_PDF"]).hyperlink is not None          # our path is linked
    assert ws.cell(3, h["ATL_PDF"]).hyperlink is None              # UNC left as plain text
    assert ws.cell(4, h["ATL_PDF"]).hyperlink is None              # file:// left as plain text
    assert ws.cell(2, h["Profile_PDF"]).hyperlink is None          # http:// left as plain text
