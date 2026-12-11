"""Combine ATL checks and the stored profile into one result per identifier. Pure functions: easy to test."""
from dataclasses import dataclass

from database.models import (AtlEntry, AtlStatus, IdType, ParsedIdentifier, ProfileStatus, ResultRow,
                             StRegistration, TaxpayerType)
from processors.taxpayer_profile import PENDING_REMARK, SOURCE as PROFILE_SOURCE


@dataclass
class AtlCheck:
    status: AtlStatus
    entry: AtlEntry | None = None
    source: str = ""
    remark: str = ""
    error: str = ""


def check_atl(pid: ParsedIdentifier, matches: dict, dataset, label: str, enabled: bool) -> AtlCheck:
    """Never reports Not Found unless an official list was actually loaded and searched."""
    if not enabled:
        return AtlCheck(AtlStatus.UNKNOWN, remark=f"{label} not checked in this run")
    if dataset is None:
        return AtlCheck(AtlStatus.UNKNOWN, error=f"No {label} dataset loaded: download or import it first")
    source = f"{label} (published {dataset['effective_date']})"
    entry = matches.get((pid.id_type, pid.normalized))
    if entry:
        return AtlCheck(AtlStatus.ACTIVE, entry, source)
    remark = f"Not on {label}"
    if pid.id_type == IdType.NTN:
        remark += " by NTN (individuals are often listed by CNIC only)"
    return AtlCheck(AtlStatus.NOT_FOUND, None, source, remark)


def merge(pid: ParsedIdentifier, it: AtlCheck, st: AtlCheck, taxpayer, profile_enabled: bool) -> ResultRow:
    """taxpayer: the stored taxpayers row (holds any human-verified IRIS profile) or None."""
    profile_done = taxpayer is not None and taxpayer["profile_status"] in (ProfileStatus.VERIFIED, ProfileStatus.FAILED)
    verified = profile_done and taxpayer["profile_status"] == ProfileStatus.VERIFIED
    entries = [e for e in (it.entry, st.entry) if e]

    name = (taxpayer["taxpayer_name"] if verified else "") or next((e.name for e in entries if e.name), "")
    business = (taxpayer["business_name"] if verified else "") or next(
        (e.business_name for e in entries if e.business_name), "")

    if verified and taxpayer["taxpayer_type"] != TaxpayerType.UNKNOWN:
        tp_type = TaxpayerType(taxpayer["taxpayer_type"])
    elif pid.id_type == IdType.CNIC or any(e.linked_cnic for e in entries):
        tp_type = TaxpayerType.INDIVIDUAL  # FBR publishes a CNIC only for individuals
    else:
        tp_type = TaxpayerType.UNKNOWN

    remarks = [pid.note, it.remark, st.remark]
    sources = [it.source, st.source]
    if profile_done:
        profile = ProfileStatus(taxpayer["profile_status"])
        st_reg = StRegistration(taxpayer["sales_tax_registered"]) if verified else StRegistration.UNKNOWN
        sources.append(f"{PROFILE_SOURCE} ({(taxpayer['profile_verified_at'] or '')[:10]})")
        remarks.append(taxpayer["profile_remarks"])
    else:
        profile, st_reg = ProfileStatus.PENDING, StRegistration.UNKNOWN
        remarks.append(PENDING_REMARK if profile_enabled else "Profile inquiry not selected")
    if st_reg == StRegistration.UNKNOWN:
        remarks.append("Sales tax registration needs IRIS Profile Inquiry (not inferred from Sales Tax ATL)")

    errors = [e for e in (it.error, st.error) if e]
    return ResultRow(
        row_number=0, input_value=pid.raw, identifier=pid.normalized or "", identifier_type=pid.id_type,
        taxpayer_name=name, business_name=business, taxpayer_type=tp_type,
        income_tax_atl_status=it.status, sales_tax_atl_status=st.status, sales_tax_registered=st_reg,
        profile_status=profile, data_source="; ".join(filter(None, sources)),
        remarks="; ".join(filter(None, remarks + errors)), is_valid=True, error="; ".join(errors),
    )


def invalid_row(row_number: int, pid: ParsedIdentifier) -> ResultRow:
    return ResultRow(row_number=row_number, input_value=pid.raw, identifier_type=IdType.INVALID,
                     profile_status=ProfileStatus.FAILED, remarks=f"Invalid identifier: {pid.note}")


def summarize(rows: list[ResultRow]) -> dict[str, int]:
    valid = [r for r in rows if r.is_valid]
    unique = {r.identifier: r for r in valid}.values()
    return {
        "Total uploaded records": len(rows),
        "Valid identifiers": len(valid),
        "Invalid identifiers": len(rows) - len(valid),
        "Duplicate records": sum(r.is_duplicate for r in rows),
        "Unique valid identifiers": len(unique),
        "Active income taxpayers (IT ATL)": sum(r.income_tax_atl_status == AtlStatus.ACTIVE for r in unique),
        "Not on / inactive in IT ATL": sum(r.income_tax_atl_status in (AtlStatus.NOT_FOUND, AtlStatus.INACTIVE)
                                           for r in unique),
        "Sales tax registered": sum(r.sales_tax_registered == StRegistration.REGISTERED for r in unique),
        "Active on Sales Tax ATL": sum(r.sales_tax_atl_status == AtlStatus.ACTIVE for r in unique),
        "Matched in at least one ATL": sum(AtlStatus.ACTIVE in (r.income_tax_atl_status, r.sales_tax_atl_status)
                                           for r in unique),
        "Pending verifications": sum(r.profile_status == ProfileStatus.PENDING for r in unique),
        "Records with processing errors": sum(bool(r.error) for r in unique),
    }
