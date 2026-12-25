from pathlib import Path
from typing import Optional

from sqlmodel import Session

from app.models.entities import (
    AuditLog,
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    ValidationResult,
    ValidationSeverity,
    utcnow,
)
from app.services import extractor, gst_validator


def process_document(
    session: Session,
    document: Document,
    file_path: Path | str,
    user_id: Optional[int] = None,
) -> tuple[Invoice, list[LineItem], list[ValidationResult]]:
    """Run extraction, persistence, GST validation, status update, and audit logging."""
    extracted = extractor.extract(file_path, mime_type=document.mime_type)

    document.extraction_method = extracted.extraction_method
    document.updated_at = utcnow()
    session.add(document)
    session.flush()

    invoice = Invoice(
        document_id=document.id,  # type: ignore[arg-type]
        client_id=document.client_id,
        financial_year_id=document.financial_year_id,
        supplier_name=extracted.supplier_name,
        supplier_gstin=extracted.supplier_gstin,
        buyer_gstin=extracted.buyer_gstin,
        invoice_number=extracted.invoice_number,
        invoice_date=extracted.invoice_date,
        place_of_supply=extracted.place_of_supply,
        taxable_value=extracted.taxable_value,
        cgst_amount=extracted.cgst_amount,
        sgst_amount=extracted.sgst_amount,
        igst_amount=extracted.igst_amount,
        round_off=extracted.round_off,
        total_amount=extracted.total_amount,
        is_duplicate=False,
    )
    session.add(invoice)
    session.flush()

    line_items: list[LineItem] = []
    for item in extracted.line_items:
        row = LineItem(
            invoice_id=invoice.id,  # type: ignore[arg-type]
            description=item.description,
            hsn_sac=item.hsn_sac,
            quantity=item.quantity,
            unit_price=item.unit_price,
            taxable_amount=item.taxable_amount,
            gst_rate=item.gst_rate,
            line_total=item.line_total,
        )
        session.add(row)
        line_items.append(row)
    session.flush()

    validation_results = gst_validator.validate_invoice(
        invoice=invoice, line_items=line_items, session=session
    )
    has_duplicate = False
    has_error = False
    for vr in validation_results:
        vr.invoice_id = invoice.id  # type: ignore[assignment]
        if vr.rule_code == "DUPLICATE_INVOICE" and not vr.passed:
            has_duplicate = True
        if not vr.passed and vr.severity == ValidationSeverity.ERROR:
            has_error = True
        session.add(vr)

    invoice.is_duplicate = has_duplicate
    session.add(invoice)

    previous_status = document.status.value
    document.status = (
        DocumentStatus.NEEDS_REVIEW if has_error else DocumentStatus.EXTRACTED
    )
    document.updated_at = utcnow()
    session.add(document)

    audit = AuditLog(
        client_id=document.client_id,
        invoice_id=invoice.id,
        user_id=user_id,
        action="document_processed",
        field_name="status",
        old_value=previous_status,
        new_value=document.status.value,
    )
    session.add(audit)

    session.commit()
    session.refresh(document)
    session.refresh(invoice)
    for row in line_items:
        session.refresh(row)
    for vr in validation_results:
        session.refresh(vr)

    return invoice, line_items, validation_results
