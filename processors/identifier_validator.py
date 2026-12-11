"""Normalize and validate Pakistani NTN / CNIC identifiers. Identifiers are always strings."""
import re

from database.models import IdType, ParsedIdentifier

_SEPARATORS = re.compile(r"[\s\-./_]")
_NTN_WITH_CHECK = re.compile(r"^([A-Za-z0-9]\d{6})-\d?$")  # 1234567-8, A123456-7, 1234567- (as FBR publishes)
_LETTER_NTN = re.compile(r"^[A-Za-z]\d{6}$")             # FBR issues NTNs starting with a letter (~35%)
_CNIC_DASHED = re.compile(r"^\d{5}-\d{7}-\d$")           # 35202-1234567-1
_SCIENTIFIC = re.compile(r"^\d(\.\d+)?e\+?\d+$", re.I)  # 3.52021E+12 -> digits already lost


def normalize(raw) -> ParsedIdentifier:
    if raw is None:
        return ParsedIdentifier(raw="", id_type=IdType.INVALID, note="Empty value")
    s = str(raw).strip().strip("'\"")
    if s.lower() in ("", "nan", "none", "null"):
        return ParsedIdentifier(raw=str(raw), id_type=IdType.INVALID, note="Empty value")
    if re.fullmatch(r"\d+\.0+", s):  # numeric cell read as float text: 1234567.0
        s = s.split(".")[0]
    if _SCIENTIFIC.match(s):
        return ParsedIdentifier(raw=s, id_type=IdType.INVALID,
                                note="Scientific notation (e.g. 3.52E+12): digits were lost by Excel; fix the source file")

    m = _NTN_WITH_CHECK.match(s)
    if m:
        return ParsedIdentifier(raw=s, normalized=m.group(1).upper(), id_type=IdType.NTN, valid=True,
                                note="Check digit removed (FBR lists match on the 7-digit NTN)" if s[-1] != "-" else "")
    if _CNIC_DASHED.match(s):
        return _cnic(s, s.replace("-", ""))

    digits = _SEPARATORS.sub("", s)
    if _LETTER_NTN.match(digits):
        return ParsedIdentifier(raw=s, normalized=digits.upper(), id_type=IdType.NTN, valid=True)
    if not digits.isdigit():
        return ParsedIdentifier(raw=s, id_type=IdType.INVALID,
                                note="Contains letters or symbols (passport/registration numbers are not supported)")
    if len(digits) == 13:
        return _cnic(s, digits)
    if len(digits) == 7:
        return ParsedIdentifier(raw=s, normalized=digits, id_type=IdType.NTN, valid=True)
    if len(digits) == 6:
        # ponytail: assumes the source spreadsheet dropped one leading zero; flagged so the user can check it.
        return ParsedIdentifier(raw=s, normalized="0" + digits, id_type=IdType.NTN, valid=True,
                                note="6 digits: leading zero restored, please confirm the NTN")
    if len(digits) == 8:
        return ParsedIdentifier(raw=s, id_type=IdType.INVALID,
                                note="8 digits: if this is an NTN with check digit write it as 1234567-8")
    return ParsedIdentifier(raw=s, id_type=IdType.INVALID,
                            note=f"{len(digits)} digits: expected 7-digit NTN or 13-digit CNIC")


def _cnic(raw: str, digits: str) -> ParsedIdentifier:
    if digits[0] == "0":
        return ParsedIdentifier(raw=raw, id_type=IdType.INVALID, note="CNIC cannot start with 0")
    return ParsedIdentifier(raw=raw, normalized=digits, id_type=IdType.CNIC, valid=True)


def mask(identifier: str | None) -> str:
    """For logs: never write full CNICs/NTNs."""
    if not identifier:
        return "<empty>"
    return "*" * max(len(identifier) - 4, 0) + identifier[-4:]
