"""Taxpayer Profile Inquiry: human-assisted workflow.

FBR's only public profile service is IRIS > Online Verifications > Taxpayer Profile Inquiry
(https://iris.fbr.gov.pk/#verifications). It requires solving a CAPTCHA for every lookup and FBR documents
no API for it, so this app never automates it. A person looks each pending taxpayer up on IRIS and records
what IRIS showed; those results are stored locally and reused in later runs and reports.
"""
import logging

import config
from database import repository as repo
from database.models import ProfileStatus, StRegistration, TaxpayerType
from pydantic import BaseModel, field_validator

SOURCE = "IRIS Taxpayer Profile Inquiry (manual)"
log = logging.getLogger(__name__)
PENDING_REMARK = (f"Awaiting human-assisted IRIS Profile Inquiry (CAPTCHA required): {config.IRIS_VERIFICATIONS_URL}")


class ManualProfile(BaseModel):
    identifier: str
    profile_status: ProfileStatus
    taxpayer_type: TaxpayerType = TaxpayerType.UNKNOWN
    taxpayer_name: str = ""
    business_name: str = ""
    sales_tax_registered: StRegistration = StRegistration.UNKNOWN
    profile_remarks: str = ""

    @field_validator("taxpayer_name", "business_name", "profile_remarks", mode="before")
    @classmethod
    def _text(cls, v):
        return "" if v is None else str(v).strip()


def save_manual_results(conn, rows: list[dict]) -> int:
    """Store results a person copied from IRIS. Only rows whose status is Verified or Failed are saved;
    each also adds a verification-history row that carries over the latest ATL statuses."""
    saved = 0
    for raw in rows:
        p = ManualProfile(**raw)
        if p.profile_status == ProfileStatus.PENDING:
            continue
        if p.profile_status == ProfileStatus.VERIFIED and not (p.taxpayer_name or p.business_name):
            raise ValueError(f"{p.identifier[-4:]}: enter the name shown by IRIS before marking it Verified")
        repo.set_profile_result(conn, p.identifier, p.profile_status, p.taxpayer_type, p.taxpayer_name,
                                p.business_name, p.sales_tax_registered, p.profile_remarks)
        tp = conn.execute("SELECT id FROM taxpayers WHERE identifier = ?", (p.identifier,)).fetchone()
        if tp is None:
            continue
        prev = repo.latest_verifications(conn, [p.identifier]).get(p.identifier)
        repo.insert_verification(
            conn, tp["id"], None,
            prev["income_tax_atl_status"] if prev else "Unknown",
            p.sales_tax_registered,
            prev["sales_tax_atl_status"] if prev else "Unknown",
            p.profile_status,
            "; ".join(filter(None, [prev["source"] if prev else "", SOURCE])),
            p.profile_remarks, "",
        )
        saved += 1
    conn.commit()
    log.info("Saved %d manual IRIS profile results", saved)
    return saved
