from datetime import date, datetime
from decimal import Decimal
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


class FinancialYearRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_id: int
    label: str
    start_date: date
    end_date: date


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


class InvoiceUpdateRequest(BaseModel):
    supplier_name: Optional[str] = None
    supplier_gstin: Optional[str] = None
    buyer_gstin: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    place_of_supply: Optional[str] = None
    taxable_value: Optional[Decimal] = None
    cgst_amount: Optional[Decimal] = None
    sgst_amount: Optional[Decimal] = None
    igst_amount: Optional[Decimal] = None
    round_off: Optional[Decimal] = None
    total_amount: Optional[Decimal] = None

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


class InvoiceDetailResponse(BaseModel):
    invoice: InvoiceRead
    document: DocumentRead
    line_items: list[LineItemRead]
    validation_results: list[ValidationResultRead]
    audit_logs: list[AuditLogRead]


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
    months: list[MonthlyRegisterRow] = Field(default_factory=list)
    grand_total: MonthlyRegisterRow
