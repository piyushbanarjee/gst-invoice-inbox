from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.entities import DocumentStatus, UserRole
from app.schemas.invoice import (
    DocumentRead,
    DocumentUploadResponse,
    InvoiceRead,
    LineItemRead,
    ValidationResultRead,
)

Money = Annotated[Decimal, Field(max_digits=14, decimal_places=2, allow_inf_nan=False)]
RoundOff = Annotated[Decimal, Field(max_digits=10, decimal_places=2, allow_inf_nan=False)]
Quantity = Annotated[Decimal, Field(max_digits=12, decimal_places=2, allow_inf_nan=False)]
GstRate = Annotated[Decimal, Field(max_digits=5, decimal_places=2, allow_inf_nan=False)]


class LoginRequest(BaseModel):
    email: str
    password: str


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    full_name: str
    role: UserRole
    is_active: bool
    must_change_password: bool = False


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=10, max_length=128)

    @field_validator("new_password")
    @classmethod
    def password_fits_bcrypt(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 UTF-8 bytes.")
        return value


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserRead


class ClientRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    gstin: str
    state_code: str
    created_at: datetime


class ClientCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    gstin: str = Field(min_length=15, max_length=15)


class FinancialYearRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_id: int
    label: str
    start_date: date
    end_date: date


class FinancialYearCreateRequest(BaseModel):
    label: str = Field(min_length=1, max_length=20)
    start_date: date
    end_date: date


class UserCreateRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=10, max_length=128)
    role: UserRole = UserRole.STAFF

    @field_validator("password")
    @classmethod
    def password_fits_bcrypt(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 UTF-8 bytes.")
        return value


class UserUpdateRequest(BaseModel):
    is_active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=10, max_length=128)

    @field_validator("password")
    @classmethod
    def password_fits_bcrypt(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and len(value.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 UTF-8 bytes.")
        return value

    @field_validator("is_active", "password", mode="after")
    @classmethod
    def _require_user_update(cls, value):
        return value


class MembershipCreateRequest(BaseModel):
    user_id: int


class MembershipRead(BaseModel):
    id: int
    user_id: int
    client_id: int
    user_email: str
    user_full_name: str
    user_role: UserRole


class DashboardSummary(BaseModel):
    total: int = 0
    queued: int = 0
    extracted: int = 0
    needs_review: int = 0
    approved: int = 0
    rejected: int = 0


class DocumentListItem(BaseModel):
    id: int
    client_id: int
    financial_year_id: int
    original_filename: str
    mime_type: str
    file_size_bytes: int
    extraction_method: Optional[str] = None
    status: DocumentStatus
    created_at: datetime
    updated_at: datetime
    invoice_id: Optional[int] = None
    supplier_name: Optional[str] = None
    supplier_gstin: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    total_amount: Optional[Decimal] = None
    is_duplicate: bool = False
    error_count: int = 0
    warning_count: int = 0


class BulkUploadFailure(BaseModel):
    filename: str
    error: str


class BulkUploadResponse(BaseModel):
    uploaded: list[DocumentUploadResponse]
    failed: list[BulkUploadFailure]


class FailedIngestionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_id: Optional[int] = None
    financial_year_id: Optional[int] = None
    filename: str
    source: str
    error_message: str
    created_at: datetime


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_id: int
    invoice_id: Optional[int] = None
    user_id: Optional[int] = None
    user_name: Optional[str] = None
    action: str
    field_name: Optional[str] = None
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    timestamp: datetime


class LineItemUpdateItem(BaseModel):
    id: Optional[int] = None
    description: str = Field(min_length=1, max_length=512)
    hsn_sac: Optional[str] = Field(default=None, max_length=16)
    quantity: Quantity
    unit_price: Money
    taxable_amount: Money
    gst_rate: GstRate
    line_total: Money

    @field_validator(
        "quantity",
        "unit_price",
        "taxable_amount",
        "gst_rate",
        "line_total",
        mode="before",
    )
    @classmethod
    def _reject_blank_line_number(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and value.strip() == ""):
            raise ValueError("Line item numeric field cannot be blank or null.")
        return value


class InvoiceUpdateRequest(BaseModel):
    supplier_name: Optional[str] = None
    supplier_gstin: Optional[str] = None
    buyer_gstin: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    place_of_supply: Optional[str] = None
    taxable_value: Optional[Money] = None
    cgst_amount: Optional[Money] = None
    sgst_amount: Optional[Money] = None
    igst_amount: Optional[Money] = None
    round_off: Optional[RoundOff] = None
    total_amount: Optional[Money] = None
    line_items: Optional[list[LineItemUpdateItem]] = None

    @field_validator(
        "taxable_value",
        "cgst_amount",
        "sgst_amount",
        "igst_amount",
        "round_off",
        "total_amount",
        mode="before",
    )
    @classmethod
    def _reject_blank_money(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and value.strip() == ""):
            raise ValueError("Monetary field cannot be blank or null.")
        return value


class InvoiceApproveRequest(BaseModel):
    pos_override_reason: Optional[str] = None
    confirm_no_line_items: bool = False


class InvoiceReopenRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class InvoiceDetailResponse(BaseModel):
    invoice: InvoiceRead
    document: DocumentRead
    line_items: list[LineItemRead]
    validation_results: list[ValidationResultRead]
    audit_logs: list[AuditLogRead]


class ExcludedInvoiceItem(BaseModel):
    invoice_id: int
    document_id: int
    invoice_number: Optional[str] = None
    supplier_name: Optional[str] = None
    total_amount: Decimal
    reasons: list[str] = Field(default_factory=list)


class MonthlyRegisterRow(BaseModel):
    month: str
    invoice_count: int
    taxable_value: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    round_off: Decimal
    total_amount: Decimal


class MonthlyRegisterResponse(BaseModel):
    client_id: int
    financial_year_id: int
    approved_count: int = 0
    exported_count: int = 0
    excluded_count: int = 0
    excluded_invoices: list[ExcludedInvoiceItem] = Field(default_factory=list)
    months: list[MonthlyRegisterRow] = Field(default_factory=list)
    grand_total: MonthlyRegisterRow
