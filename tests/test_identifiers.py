import pytest

from database.models import IdType
from processors.identifier_validator import mask, normalize


@pytest.mark.parametrize("raw", ["91000-0000002-1", "9100000000021", " 91000 0000002 1 ", "9100000000021.0"])
def test_valid_individual_cnic(raw):
    p = normalize(raw)
    assert p.valid and p.id_type == IdType.CNIC and p.normalized == "9100000000021"


@pytest.mark.parametrize("raw,expected", [("9000001", "9000001"), ("9000001-3", "9000001"), ("9000001-", "9000001"),
                                          ("J900007", "J900007"), ("j900007-2", "J900007"), ("J 900007", "J900007")])
def test_valid_company_ntn(raw, expected):
    p = normalize(raw)
    assert p.valid and p.id_type == IdType.NTN and p.normalized == expected


@pytest.mark.parametrize("raw", ["", None, "nan", "ABC123", "12345", "123456789012", "12345678",
                                 "0100000000021", "9.10000E+12", "AB1234567"])
def test_invalid_identifiers(raw):
    p = normalize(raw)
    assert not p.valid and p.id_type == IdType.INVALID and p.note


def test_leading_zero_preserved():
    p = normalize("0900005")
    assert p.normalized == "0900005" and isinstance(p.normalized, str)


def test_lost_leading_zero_is_restored_and_flagged():
    p = normalize("900005")
    assert p.valid and p.normalized == "0900005" and "leading zero" in p.note


def test_mask_hides_identifier():
    assert mask("9100000000021") == "*********0021"
    assert mask(None) == "<empty>"
