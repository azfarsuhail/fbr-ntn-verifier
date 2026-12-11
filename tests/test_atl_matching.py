import pandas as pd

from conftest import CNIC_IND, CNIC_ONLY, NTN_ABSENT, NTN_CO, NTN_IND, NTN_LETTER, NTN_ST_ONLY, NTN_ZERO
from database.models import AtlStatus, ProfileStatus, StRegistration, TaxpayerType
from processors import taxpayer_profile
from services.verification_service import Mode, Options, run


def _run(conn, values, **opts):
    df = pd.DataFrame({"NTN": values})
    return run(conn, df, "NTN", "input.csv", Options(**opts))


def by_input(result):
    return {r.input_value: r for r in result.rows}


def test_income_tax_atl_matching(loaded):
    r = by_input(_run(loaded, [f"{NTN_CO}-3", NTN_IND, CNIC_IND, CNIC_ONLY, NTN_ZERO]))
    assert r[f"{NTN_CO}-3"].income_tax_atl_status == AtlStatus.ACTIVE
    assert r[f"{NTN_CO}-3"].taxpayer_name == "SYNTHETIC CO LTD"
    assert r[f"{NTN_CO}-3"].taxpayer_type == TaxpayerType.UNKNOWN  # no CNIC on the list: type is not guessed
    assert r[NTN_IND].income_tax_atl_status == AtlStatus.ACTIVE
    assert r[NTN_IND].taxpayer_type == TaxpayerType.INDIVIDUAL     # list row carries a CNIC
    assert r[CNIC_IND].income_tax_atl_status == AtlStatus.ACTIVE   # same row, found via its CNIC
    assert r[CNIC_ONLY].income_tax_atl_status == AtlStatus.ACTIVE
    assert r[NTN_ZERO].income_tax_atl_status == AtlStatus.ACTIVE
    assert "FBR Income Tax ATL (published 2026-12-01)" in r[NTN_ZERO].data_source


def test_sales_tax_atl_matching_never_implies_registration(loaded):
    r = by_input(_run(loaded, [NTN_CO, NTN_ST_ONLY, NTN_IND]))
    assert r[NTN_CO].sales_tax_atl_status == AtlStatus.ACTIVE
    assert r[NTN_ST_ONLY].sales_tax_atl_status == AtlStatus.ACTIVE
    assert r[NTN_ST_ONLY].income_tax_atl_status == AtlStatus.NOT_FOUND
    assert r[NTN_IND].sales_tax_atl_status == AtlStatus.NOT_FOUND
    assert all(x.sales_tax_registered == StRegistration.UNKNOWN for x in r.values())


def test_missing_atl_record_is_not_found_not_inactive(loaded):
    r = by_input(_run(loaded, [NTN_ABSENT]))[NTN_ABSENT]
    assert r.income_tax_atl_status == AtlStatus.NOT_FOUND
    assert r.sales_tax_atl_status == AtlStatus.NOT_FOUND
    assert r.error == ""


def test_ntn_never_matches_cnic_with_same_digits(loaded):
    # the CNIC-only individual must not be found by an NTN, and vice versa
    r = by_input(_run(loaded, [CNIC_ONLY[:7]]))[CNIC_ONLY[:7]]
    assert r.income_tax_atl_status == AtlStatus.NOT_FOUND


def test_no_dataset_means_unknown_with_error(conn):
    r = _run(conn, [NTN_CO]).rows[0]
    assert r.income_tax_atl_status == AtlStatus.UNKNOWN
    assert r.sales_tax_atl_status == AtlStatus.UNKNOWN
    assert "No FBR Income Tax ATL dataset loaded" in r.error


def test_disabled_check_is_unknown(loaded):
    r = _run(loaded, [NTN_CO], income_tax=False).rows[0]
    assert r.income_tax_atl_status == AtlStatus.UNKNOWN and r.error == ""
    assert r.sales_tax_atl_status == AtlStatus.ACTIVE


def test_unknown_profile_status_is_pending(loaded):
    r = _run(loaded, [NTN_CO]).rows[0]
    assert r.profile_status == ProfileStatus.PENDING
    assert "IRIS Profile Inquiry" in r.remarks


def test_duplicates_and_invalid_rows_are_reported(loaded):
    res = _run(loaded, [NTN_CO, f"{NTN_CO}-3", "bad-value", NTN_CO])
    rows = res.rows
    assert [r.is_duplicate for r in rows] == [False, True, False, True]
    assert "Duplicate of row 1" in rows[1].remarks
    assert not rows[2].is_valid and rows[2].profile_status == ProfileStatus.FAILED
    assert res.stats["Invalid identifiers"] == 1 and res.stats["Unique valid identifiers"] == 1


def test_manual_profile_then_history_and_reuse(loaded):
    _run(loaded, [NTN_CO])
    taxpayer_profile.save_manual_results(loaded, [dict(
        identifier=NTN_CO, profile_status="Verified", taxpayer_type="Company", taxpayer_name="SYNTHETIC CO LTD",
        business_name="SYNTHETIC CO", sales_tax_registered="Registered", profile_remarks="")])
    r = _run(loaded, [NTN_CO]).rows[0]
    assert r.profile_status == ProfileStatus.VERIFIED
    assert r.sales_tax_registered == StRegistration.REGISTERED
    assert r.taxpayer_type == TaxpayerType.COMPANY
    # one taxpayer, several verification runs kept
    assert loaded.execute("SELECT COUNT(*) FROM taxpayers").fetchone()[0] == 1
    assert loaded.execute("SELECT COUNT(*) FROM verifications").fetchone()[0] == 3
    # "missing data" mode reuses complete records instead of re-verifying
    reused = _run(loaded, [NTN_CO], mode=Mode.MISSING).rows[0]
    assert "Reused result" in reused.remarks and reused.profile_status == ProfileStatus.VERIFIED
    assert loaded.execute("SELECT COUNT(*) FROM verifications").fetchone()[0] == 3


def test_letter_prefixed_ntn_matches_both_lists(loaded):
    r = _run(loaded, [f"{NTN_LETTER.lower()}-2"]).rows[0]
    assert r.identifier == NTN_LETTER
    assert r.income_tax_atl_status == AtlStatus.ACTIVE and r.sales_tax_atl_status == AtlStatus.ACTIVE
