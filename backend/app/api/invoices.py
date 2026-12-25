from decimal import Decimal
import json
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlmodel import Session, delete, select

from app.core.security import (
    get_accessible_client_ids,
    get_current_user,
    require_client_access,
)
from app.db.session import get_session
from app.models.entities import (
    AuditLog,
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    User,
    ValidationResult,
    ValidationSeverity,
    utcnow,
)
from app.schemas.api import (
    AuditLogRead,
    InvoiceApproveRequest,
    InvoiceDetailResponse,
    InvoiceReopenRequest,
    InvoiceUpdateRequest,
)
from app.schemas.invoice import (
    DocumentRead,
    InvoiceRead,
    LineItemRead,
    ValidationResultRead,
)
from app.services import gst_validator

router = APIRouter(prefix="/api", tags=["invoices"])


def _fmt_audit_value(val: object) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, Decimal):
        return f"{val:.2f}"
    return str(val)


def _enrich_audit_logs(session: Session, logs: list[AuditLog]) -> list[AuditLogRead]:
    user_ids = {log.user_id for log in logs if log.user_id is not None}
    user_names: dict[int, str] = {}
    if user_ids:
        users = session.exec(
            select(User).where(User.id.in_(user_ids))  # type: ignore[union-attr]
        ).all()
        user_names = {u.id: u.full_name for u in users if u.id is not None}
    return [
        AuditLogRead(
            id=log.id,  # type: ignore[arg-type]
            client_id=log.client_id,
            invoice_id=log.invoice_id,
            user_id=log.user_id,
            user_name=user_names.get(log.user_id) if log.user_id is not None else None,
            action=log.action,
            field_name=log.field_name,
            old_value=log.old_value,
            new_value=log.new_value,
            timestamp=log.timestamp,
        )
        for log in logs
    ]


def _build_invoice_detail(session: Session, invoice: Invoice) -> InvoiceDetailResponse:
    document = session.get(Document, invoice.document_id)
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Associated document not found.",
        )
    line_items = session.exec(
        select(LineItem).where(LineItem.invoice_id == invoice.id).order_by(LineItem.id)
    ).all()
    validation_results = session.exec(
        select(ValidationResult)
        .where(ValidationResult.invoice_id == invoice.id)
        .order_by(ValidationResult.id)
    ).all()
    audit_logs = session.exec(
        select(AuditLog)
        .where(AuditLog.invoice_id == invoice.id)
        .order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
    ).all()
    return InvoiceDetailResponse(
        invoice=InvoiceRead.model_validate(invoice),
        document=DocumentRead.model_validate(document),
        line_items=[LineItemRead.model_validate(li) for li in line_items],
        validation_results=[
            ValidationResultRead.model_validate(vr) for vr in validation_results
        ],
        audit_logs=_enrich_audit_logs(session, list(audit_logs)),
    )


def _get_invoice_with_access(
    invoice_id: int, user: User, session: Session
) -> Invoice:
    invoice = session.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Invoice {invoice_id} not found.",
        )
    require_client_access(invoice.client_id, user, session)
    return invoice


@router.get("/invoices/{invoice_id}", response_model=InvoiceDetailResponse)
def get_invoice(
    invoice_id: int,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> InvoiceDetailResponse:
    invoice = _get_invoice_with_access(invoice_id, current_user, session)
    return _build_invoice_detail(session, invoice)


@router.patch("/invoices/{invoice_id}", response_model=InvoiceDetailResponse)
def update_invoice(
    invoice_id: int,
    payload: InvoiceUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> InvoiceDetailResponse:
    invoice = _get_invoice_with_access(invoice_id, current_user, session)
    document = session.get(Document, invoice.document_id)
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Associated document not found.",
        )
    if document.status in (DocumentStatus.APPROVED, DocumentStatus.REJECTED):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Reviewed invoices must be reopened before editing.")

    changes_made = False
    for field_name in payload.model_fields_set:
        if field_name == "line_items":
            continue
        new_value = getattr(payload, field_name)
        old_value = getattr(invoice, field_name)
        if _fmt_audit_value(old_value) == _fmt_audit_value(new_value):
            continue
        setattr(invoice, field_name, new_value)
        session.add(
            AuditLog(
                client_id=invoice.client_id,
                invoice_id=invoice.id,
                user_id=current_user.id,
                action="field_updated",
                field_name=field_name,
                old_value=_fmt_audit_value(old_value),
                new_value=_fmt_audit_value(new_value),
            )
        )
        changes_made = True

    if "line_items" in payload.model_fields_set and payload.line_items is not None:
        existing_items = list(
            session.exec(
                select(LineItem)
                .where(LineItem.invoice_id == invoice.id)
                .order_by(LineItem.id)
            ).all()
        )
        attrs = ("description", "hsn_sac", "quantity", "unit_price", "taxable_amount", "gst_rate", "line_total")
        def item_values(item):
            return {key: (str(getattr(item, key)).strip() if getattr(item, key) is not None else None) for key in attrs}
        old_snapshot = [item_values(li) for li in existing_items]
        new_snapshot = [item_values(li) for li in payload.line_items]
        if old_snapshot != new_snapshot:
            item_diffs = [
                {"index": idx, "old": old, "new": new}
                for idx, (old, new) in enumerate(zip(old_snapshot, new_snapshot))
                if old != new
            ]
            if len(old_snapshot) != len(new_snapshot):
                item_diffs.append({"index": "length", "old": len(old_snapshot), "new": len(new_snapshot)})
            session.exec(
                delete(LineItem).where(LineItem.invoice_id == invoice.id)  # type: ignore[arg-type]
            )
            for item_in in payload.line_items:
                session.add(
                    LineItem(
                        invoice_id=invoice.id,  # type: ignore[arg-type]
                        description=item_in.description.strip(),
                        hsn_sac=item_in.hsn_sac.strip() if item_in.hsn_sac else None,
                        quantity=item_in.quantity,
                        unit_price=item_in.unit_price,
                        taxable_amount=item_in.taxable_amount,
                        gst_rate=item_in.gst_rate,
                        line_total=item_in.line_total,
                    )
                )
            session.add(
                AuditLog(
                    client_id=invoice.client_id,
                    invoice_id=invoice.id,
                    user_id=current_user.id,
                    action="line_items_updated",
                    field_name="line_items",
                    old_value=json.dumps([diff["old"] for diff in item_diffs], separators=(",", ":")),
                    new_value=json.dumps([diff["new"] for diff in item_diffs], separators=(",", ":")),
                )
            )
            changes_made = True

    session.add(invoice)
    session.flush()

    # Re-run deterministic GST validation against updated values
    line_items = session.exec(
        select(LineItem).where(LineItem.invoice_id == invoice.id).order_by(LineItem.id)
    ).all()
    session.exec(
        delete(ValidationResult).where(ValidationResult.invoice_id == invoice.id)  # type: ignore[arg-type]
    )
    new_results = gst_validator.validate_invoice(
        invoice=invoice, line_items=line_items, session=session
    )
    has_duplicate = False
    has_issue = False
    for vr in new_results:
        vr.invoice_id = invoice.id  # type: ignore[assignment]
        if vr.rule_code == "DUPLICATE_INVOICE" and not vr.passed:
            has_duplicate = True
        if not vr.passed:
            has_issue = True
        session.add(vr)

    invoice.is_duplicate = has_duplicate
    session.add(invoice)

    new_status = (
        DocumentStatus.NEEDS_REVIEW if has_issue else DocumentStatus.EXTRACTED
    )
    if changes_made or document.status not in (
        DocumentStatus.APPROVED,
        DocumentStatus.REJECTED,
    ):
        if document.status != new_status:
            session.add(
                AuditLog(
                    client_id=invoice.client_id,
                    invoice_id=invoice.id,
                    user_id=current_user.id,
                    action="status_changed",
                    field_name="status",
                    old_value=document.status.value,
                    new_value=new_status.value,
                )
            )
        document.status = new_status
        document.updated_at = utcnow()
        session.add(document)

    session.commit()
    session.refresh(invoice)
    return _build_invoice_detail(session, invoice)


@router.post("/invoices/{invoice_id}/reopen", response_model=InvoiceDetailResponse)
def reopen_invoice(invoice_id: int, payload: InvoiceReopenRequest, current_user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> InvoiceDetailResponse:
    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(status_code=422, detail="A reason is required to reopen an invoice.")
    invoice = _get_invoice_with_access(invoice_id, current_user, session)
    document = session.get(Document, invoice.document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Associated document not found.")
    if document.status not in (DocumentStatus.APPROVED, DocumentStatus.REJECTED):
        raise HTTPException(status_code=409, detail="Only approved or rejected invoices can be reopened.")
    old_status = document.status
    document.status = DocumentStatus.NEEDS_REVIEW
    document.updated_at = utcnow()
    session.add(document)
    session.add(AuditLog(client_id=invoice.client_id, invoice_id=invoice.id, user_id=current_user.id, action="invoice_reopened", field_name="status", old_value=old_status.value, new_value=f"needs_review: {reason}"))
    session.commit()
    session.refresh(invoice)
    return _build_invoice_detail(session, invoice)


def _transition_review_status(
    invoice_id: int,
    target_status: DocumentStatus,
    action_name: str,
    current_user: User,
    session: Session,
) -> InvoiceDetailResponse:
    invoice = _get_invoice_with_access(invoice_id, current_user, session)
    document = session.get(Document, invoice.document_id)
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Associated document not found.",
        )

    if document.status not in (DocumentStatus.NEEDS_REVIEW, DocumentStatus.EXTRACTED):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot transition invoice from {document.status.value} to {target_status.value}.",
        )

    old_status = document.status.value
    document.status = target_status
    document.updated_at = utcnow()
    invoice.reviewed_by = current_user.id
    invoice.reviewed_at = utcnow()

    session.add(document)
    session.add(invoice)
    session.add(
        AuditLog(
            client_id=invoice.client_id,
            invoice_id=invoice.id,
            user_id=current_user.id,
            action=action_name,
            field_name="status",
            old_value=old_status,
            new_value=target_status.value,
        )
    )
    session.commit()
    session.refresh(invoice)
    return _build_invoice_detail(session, invoice)


@router.post("/invoices/{invoice_id}/approve", response_model=InvoiceDetailResponse)
def approve_invoice(
    invoice_id: int,
    payload: Optional[InvoiceApproveRequest] = Body(default=None),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> InvoiceDetailResponse:
    invoice = _get_invoice_with_access(invoice_id, current_user, session)
    document = session.get(Document, invoice.document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Associated document not found.")
    if document.status not in (DocumentStatus.NEEDS_REVIEW, DocumentStatus.EXTRACTED):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot transition invoice from {document.status.value} to approved.",
        )
    if not (invoice.supplier_name or "").strip():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot approve invoice: supplier_name is missing or blank.",
        )

    # Always re-run validation immediately before approval so duplicate keys or
    # other invoice edits made after the last save cannot bypass the gate.
    line_items = list(
        session.exec(
            select(LineItem)
            .where(LineItem.invoice_id == invoice.id)
            .order_by(LineItem.id)
        ).all()
    )
    session.exec(
        delete(ValidationResult).where(ValidationResult.invoice_id == invoice.id)  # type: ignore[arg-type]
    )
    new_results = gst_validator.validate_invoice(
        invoice=invoice, line_items=line_items, session=session
    )
    has_duplicate = False
    has_issue = False
    for vr in new_results:
        vr.invoice_id = invoice.id  # type: ignore[assignment]
        if vr.rule_code == "DUPLICATE_INVOICE" and not vr.passed:
            has_duplicate = True
        if not vr.passed:
            has_issue = True
        session.add(vr)
    invoice.is_duplicate = has_duplicate
    session.add(invoice)

    failed_rules = [vr for vr in new_results if not vr.passed]
    failed_codes = sorted(
        {vr.rule_code for vr in failed_rules if vr.severity == ValidationSeverity.ERROR}
    )
    if invoice.is_duplicate and "DUPLICATE_INVOICE" not in failed_codes:
        failed_codes.append("DUPLICATE_INVOICE")

    def abort_blocked(detail: str) -> None:
        if has_issue:
            new_status = DocumentStatus.NEEDS_REVIEW
            if document.status != new_status:
                old_status = document.status.value
                document.status = new_status
                document.updated_at = utcnow()
                session.add(document)
                session.add(
                    AuditLog(
                        client_id=invoice.client_id,
                        invoice_id=invoice.id,
                        user_id=current_user.id,
                        action="status_changed",
                        field_name="status",
                        old_value=old_status,
                        new_value=new_status.value,
                    )
                )
        session.commit()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)

    if failed_codes:
        abort_blocked(
            "Cannot approve invoice while blocking validation rules are failing: "
            + ", ".join(failed_codes)
            + "."
        )

    pos_warning = next(
        (vr for vr in failed_rules if vr.rule_code == "POS_MISMATCH"), None
    )
    pos_reason = (payload.pos_override_reason or "").strip() if payload else ""
    if pos_warning is not None and not pos_reason:
        abort_blocked(
            "POS_MISMATCH warning requires a non-empty override reason "
            "(pos_override_reason) to approve bill-to/ship-to invoices."
        )

    line_item_count = len(line_items)
    confirm_no_items = bool(payload.confirm_no_line_items) if payload else False
    if line_item_count == 0 and not confirm_no_items:
        abort_blocked(
            "Invoice has 0 line items. Explicit confirmation "
            "(confirm_no_line_items=true) is required before approving."
        )

    if pos_warning is not None:
        session.add(
            AuditLog(
                client_id=invoice.client_id,
                invoice_id=invoice.id,
                user_id=current_user.id,
                action="pos_override",
                field_name="place_of_supply",
                old_value=invoice.place_of_supply,
                new_value=pos_reason,
            )
        )
    if line_item_count == 0 and confirm_no_items:
        session.add(
            AuditLog(
                client_id=invoice.client_id,
                invoice_id=invoice.id,
                user_id=current_user.id,
                action="no_line_items_confirmed",
                field_name="line_items",
                old_value="0",
                new_value="confirmed",
            )
        )

    return _transition_review_status(
        invoice_id=invoice_id,
        target_status=DocumentStatus.APPROVED,
        action_name="invoice_approved",
        current_user=current_user,
        session=session,
    )


@router.post("/invoices/{invoice_id}/reject", response_model=InvoiceDetailResponse)
def reject_invoice(
    invoice_id: int,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> InvoiceDetailResponse:
    return _transition_review_status(
        invoice_id=invoice_id,
        target_status=DocumentStatus.REJECTED,
        action_name="invoice_rejected",
        current_user=current_user,
        session=session,
    )


@router.get("/audit-logs", response_model=list[AuditLogRead])
def list_audit_logs(
    client_id: Optional[int] = Query(default=None),
    invoice_id: Optional[int] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> list[AuditLogRead]:
    stmt = select(AuditLog).order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())

    if client_id is not None:
        require_client_access(client_id, current_user, session)
        stmt = stmt.where(AuditLog.client_id == client_id)
    else:
        accessible_ids = get_accessible_client_ids(current_user, session)
        if accessible_ids is not None:
            if not accessible_ids:
                return []
            stmt = stmt.where(AuditLog.client_id.in_(accessible_ids))  # type: ignore[union-attr]

    if invoice_id is not None:
        inv = session.get(Invoice, invoice_id)
        if inv is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Invoice {invoice_id} not found.",
            )
        require_client_access(inv.client_id, current_user, session)
        stmt = stmt.where(AuditLog.invoice_id == invoice_id)

    logs = list(session.exec(stmt.limit(limit)).all())
    return _enrich_audit_logs(session, logs)
