"""Status vocabularies and validated record shapes."""
from enum import StrEnum

from pydantic import BaseModel


class IdType(StrEnum):
    CNIC = "CNIC"
    NTN = "NTN"
    INVALID = "Invalid"


class TaxpayerType(StrEnum):
    INDIVIDUAL = "Individual"
    COMPANY = "Company"
    AOP = "AOP"
    UNKNOWN = "Unknown"


class AtlStatus(StrEnum):
    ACTIVE = "Active"
    INACTIVE = "Inactive"      # only ever set from a human-checked IRIS result, never inferred
    NOT_FOUND = "Not Found"    # an official list was checked and the identifier is not on it
    UNKNOWN = "Unknown"        # not checked, or the check could not be done


class StRegistration(StrEnum):
    REGISTERED = "Registered"
    NOT_REGISTERED = "Not Registered"
    UNKNOWN = "Unknown"


class ProfileStatus(StrEnum):
    VERIFIED = "Verified"
    PENDING = "Pending"
    FAILED = "Failed"


class DatasetType(StrEnum):
    INCOME_TAX_ATL = "income_tax_atl"
    SALES_TAX_ATL = "sales_tax_atl"


class ParsedIdentifier(BaseModel):
    raw: str
    normalized: str | None = None
    id_type: IdType
    valid: bool = False
    note: str = ""


class AtlEntry(BaseModel):
    id_type: IdType
    identifier: str
    name: str = ""
    business_name: str = ""
    linked_cnic: str = ""   # CNIC published on the same ATL row (means the taxpayer is an individual)


class ResultRow(BaseModel):
    row_number: int
    input_value: str
    identifier: str = ""
    identifier_type: IdType = IdType.INVALID
    taxpayer_name: str = ""
    business_name: str = ""
    taxpayer_type: TaxpayerType = TaxpayerType.UNKNOWN
    income_tax_atl_status: AtlStatus = AtlStatus.UNKNOWN
    sales_tax_registered: StRegistration = StRegistration.UNKNOWN
    sales_tax_atl_status: AtlStatus = AtlStatus.UNKNOWN
    profile_status: ProfileStatus = ProfileStatus.PENDING
    data_source: str = ""
    last_verified: str = ""
    remarks: str = ""
    is_valid: bool = False
    is_duplicate: bool = False
    error: str = ""


# Column titles used in the UI and in every export, in this order.
REPORT_COLUMNS = {
    "row_number": "Row",
    "input_value": "Input Value",
    "identifier": "NTN / CNIC",
    "identifier_type": "Identifier Type",
    "taxpayer_name": "Taxpayer Name",
    "business_name": "Business Name",
    "taxpayer_type": "Taxpayer Type",
    "income_tax_atl_status": "Income Tax ATL Status",
    "sales_tax_registered": "Sales Tax Registration",
    "sales_tax_atl_status": "Sales Tax ATL Status",
    "profile_status": "Profile Verification",
    "data_source": "Data Source",
    "last_verified": "Last Verified",
    "remarks": "Error / Remarks",
}
