from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Optional

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UserRole(str, Enum):
    ADMIN = "admin"
    STAFF = "staff"


class DocumentStatus(str, Enum):
    QUEUED = "queued"
    EXTRACTED = "extracted"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class ValidationSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


class User(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(unique=True, index=True, max_length=255)
    full_name: str = Field(max_length=255)
    password_hash: str = Field(max_length=255)
    role: UserRole = Field(default=UserRole.STAFF)
    is_active: bool = Field(default=True)
    must_change_password: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)


class Client(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(max_length=255)
    gstin: str = Field(index=True, max_length=15)
    state_code: str = Field(max_length=2)
    created_at: datetime = Field(default_factory=utcnow)


class ClientMembership(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("user_id", "client_id", name="uq_client_membership"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    client_id: int = Field(foreign_key="client.id", index=True)


class FinancialYear(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("client_id", "label", name="uq_client_financial_year"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    client_id: int = Field(foreign_key="client.id", index=True)
    label: str = Field(max_length=20)
    start_date: date
    end_date: date


class Document(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    client_id: int = Field(foreign_key="client.id", index=True)
    financial_year_id: int = Field(foreign_key="financialyear.id", index=True)
    original_filename: str = Field(max_length=255)
    stored_filename: str = Field(unique=True, index=True, max_length=255)
    mime_type: str = Field(max_length=127)
    file_size_bytes: int = Field(ge=0)
    extraction_method: Optional[str] = Field(default=None, max_length=64)
    status: DocumentStatus = Field(default=DocumentStatus.QUEUED, index=True)
    uploaded_by: int = Field(foreign_key="user.id")
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Invoice(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    document_id: int = Field(foreign_key="document.id", unique=True, index=True)
    client_id: int = Field(foreign_key="client.id", index=True)
    financial_year_id: int = Field(foreign_key="financialyear.id", index=True)
    supplier_name: Optional[str] = Field(default=None, max_length=255)
    supplier_gstin: Optional[str] = Field(default=None, index=True, max_length=15)
    buyer_gstin: Optional[str] = Field(default=None, max_length=15)
    invoice_number: Optional[str] = Field(default=None, index=True, max_length=64)
    invoice_date: Optional[date] = Field(default=None)
    place_of_supply: Optional[str] = Field(default=None, max_length=64)
    taxable_value: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    cgst_amount: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    sgst_amount: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    igst_amount: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    round_off: Decimal = Field(
        default=Decimal("0.00"), max_digits=10, decimal_places=2
    )
    total_amount: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    is_duplicate: bool = Field(default=False)
    reviewed_by: Optional[int] = Field(default=None, foreign_key="user.id")
    reviewed_at: Optional[datetime] = Field(default=None)


class LineItem(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    invoice_id: int = Field(foreign_key="invoice.id", index=True)
    description: str = Field(max_length=512)
    hsn_sac: Optional[str] = Field(default=None, max_length=16)
    quantity: Decimal = Field(
        default=Decimal("1.00"), max_digits=12, decimal_places=2
    )
    unit_price: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    taxable_amount: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    gst_rate: Decimal = Field(
        default=Decimal("0.00"), max_digits=5, decimal_places=2
    )
    line_total: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )


class ValidationResult(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    invoice_id: int = Field(foreign_key="invoice.id", index=True)
    rule_code: str = Field(index=True, max_length=64)
    severity: ValidationSeverity
    passed: bool
    message: str
    field_name: Optional[str] = Field(default=None, max_length=64)


class AuditLog(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    client_id: int = Field(foreign_key="client.id", index=True)
    invoice_id: Optional[int] = Field(default=None, foreign_key="invoice.id", index=True)
    user_id: Optional[int] = Field(default=None, foreign_key="user.id")
    action: str = Field(max_length=64)
    field_name: Optional[str] = Field(default=None, max_length=64)
    old_value: Optional[str] = Field(default=None)
    new_value: Optional[str] = Field(default=None)
    timestamp: datetime = Field(default_factory=utcnow, index=True)


class FailedIngestion(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    client_id: Optional[int] = Field(default=None, foreign_key="client.id", index=True)
    financial_year_id: Optional[int] = Field(default=None, foreign_key="financialyear.id")
    filename: str = Field(max_length=255)
    source: str = Field(default="watcher", max_length=32)
    error_message: str
    created_at: datetime = Field(default_factory=utcnow, index=True)
