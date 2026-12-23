from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.models.entities import DocumentStatus, ValidationSeverity

ExtractionMethod = Literal["pdf_text", "tesseract_ocr"]


class ExtractedLineItem(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    description: str
    hsn_sac: Optional[str] = None
    quantity: Decimal = Decimal("1.00")
    unit_price: Decimal = Decimal("0.00")
    taxable_amount: Decimal = Decimal("0.00")
    gst_rate: Decimal = Decimal("0.00")
    line_total: Decimal = Decimal("0.00")


class ExtractedInvoice(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    supplier_name: Optional[str] = None
    supplier_gstin: Optional[str] = None
    buyer_name: Optional[str] = None
    buyer_gstin: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    place_of_supply: Optional[str] = None
    taxable_value: Decimal = Decimal("0.00")
    cgst_amount: Decimal = Decimal("0.00")
    sgst_amount: Decimal = Decimal("0.00")
    igst_amount: Decimal = Decimal("0.00")
    round_off: Decimal = Decimal("0.00")
    total_amount: Decimal = Decimal("0.00")
    line_items: list[ExtractedLineItem] = Field(default_factory=list)
    extraction_method: ExtractionMethod
    raw_text: str = ""
    llm_provider: Optional[str] = None
    warnings: list[str] = Field(default_factory=list)


class ValidationResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    invoice_id: int
    rule_code: str
    severity: ValidationSeverity
    passed: bool
    message: str
    field_name: Optional[str] = None


class LineItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    invoice_id: int
    description: str
    hsn_sac: Optional[str] = None
    quantity: Decimal
    unit_price: Decimal
    taxable_amount: Decimal
    gst_rate: Decimal
    line_total: Decimal


class InvoiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: int
    client_id: int
    financial_year_id: int
    supplier_name: Optional[str] = None
    supplier_gstin: Optional[str] = None
    buyer_gstin: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    place_of_supply: Optional[str] = None
    taxable_value: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    round_off: Decimal
    total_amount: Decimal
    is_duplicate: bool
    reviewed_by: Optional[int] = None
    reviewed_at: Optional[datetime] = None


class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_id: int
    financial_year_id: int
    original_filename: str
    stored_filename: str
    mime_type: str
    file_size_bytes: int
    extraction_method: Optional[str] = None
    status: DocumentStatus
    uploaded_by: int
    created_at: datetime
    updated_at: datetime


class DocumentUploadResponse(BaseModel):
    document: DocumentRead
    invoice: InvoiceRead
    line_items: list[LineItemRead]
    validation_results: list[ValidationResultRead]
