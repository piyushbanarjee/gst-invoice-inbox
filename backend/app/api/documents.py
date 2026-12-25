import os
import logging
from pathlib import Path
from typing import Optional
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from sqlalchemy import or_
from sqlmodel import Session, select

from app.core.security import (
    get_accessible_client_ids,
    get_current_user,
    require_client_access,
)
from app.db.session import get_session
from app.models.entities import (
    Document,
    DocumentStatus,
    FailedIngestion,
    FinancialYear,
    Invoice,
    User,
    UserRole,
    ValidationResult,
    ValidationSeverity,
)
from app.schemas.api import (
    BulkUploadFailure,
    BulkUploadResponse,
    DocumentListItem,
    FailedIngestionRead,
)
from app.schemas.invoice import (
    DocumentRead,
    DocumentUploadResponse,
    InvoiceRead,
    LineItemRead,
    ValidationResultRead,
)
from app.services.extractor import ExtractionError
from app.services.pipeline import process_document

router = APIRouter(prefix="/api/documents", tags=["documents"])
logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
DEFAULT_UPLOAD_DIR = REPO_ROOT / "uploads"
ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}
EXT_MIME_MAP = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
MAGIC_PREFIXES = {".pdf": b"%PDF-", ".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_FILENAME_LENGTH = 255
MAX_BULK_FILES = 10
MAX_BULK_TOTAL_BYTES = 100 * 1024 * 1024


def get_upload_dir() -> Path:
    path = Path(os.getenv("UPLOAD_DIR", str(DEFAULT_UPLOAD_DIR)))
    path.mkdir(parents=True, exist_ok=True)
    return path


async def _ingest_single_file(
    *,
    file: UploadFile,
    client_id: int,
    financial_year_id: int,
    user: User,
    session: Session,
) -> DocumentUploadResponse:
    original_name = Path(file.filename or "").name[:MAX_FILENAME_LENGTH]
    ext = Path(original_name).suffix.lower()
    if not original_name or ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}.",
        )

    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File '{original_name}' is empty.",
        )
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File '{original_name}' exceeds maximum size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )
    if not content.startswith(MAGIC_PREFIXES[ext]):
        err_msg = f"File '{original_name}' does not match its declared file type."
        session.add(
            FailedIngestion(
                client_id=client_id,
                financial_year_id=financial_year_id,
                filename=original_name,
                source="upload",
                error_message=err_msg,
            )
        )
        session.commit()
        raise HTTPException(status_code=400, detail=err_msg)

    upload_dir = get_upload_dir()
    stored_filename = f"{uuid4().hex}{ext}"
    dest_path = upload_dir / stored_filename
    await run_in_threadpool(dest_path.write_bytes, content)

    document = Document(
        client_id=client_id,
        financial_year_id=financial_year_id,
        original_filename=original_name,
        stored_filename=stored_filename,
        mime_type=EXT_MIME_MAP[ext],
        file_size_bytes=len(content),
        status=DocumentStatus.QUEUED,
        uploaded_by=user.id,  # type: ignore[arg-type]
    )
    try:
        invoice, line_items, validation_results = await run_in_threadpool(
            process_document,
            session=session,
            document=document,
            file_path=dest_path,
            user_id=user.id,
        )
    except ExtractionError as exc:
        session.rollback()
        if dest_path.exists():
            dest_path.unlink()
        session.add(
            FailedIngestion(
                client_id=client_id,
                financial_year_id=financial_year_id,
                filename=original_name,
                source="upload",
                error_message=str(exc)[:1000],
            )
        )
        session.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except Exception:
        session.rollback()
        if dest_path.exists():
            dest_path.unlink()
        raise

    return DocumentUploadResponse(
        document=DocumentRead.model_validate(document),
        invoice=InvoiceRead.model_validate(invoice),
        line_items=[LineItemRead.model_validate(li) for li in line_items],
        validation_results=[
            ValidationResultRead.model_validate(vr) for vr in validation_results
        ],
    )


def _validate_client_and_fy(
    client_id: int, financial_year_id: int, user: User, session: Session
) -> None:
    require_client_access(client_id, user, session)
    fy = session.get(FinancialYear, financial_year_id)
    if fy is None or fy.client_id != client_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Financial year {financial_year_id} not found for client {client_id}.",
        )


@router.get("", response_model=list[DocumentListItem])
def list_documents(
    client_id: Optional[int] = Query(default=None),
    financial_year_id: Optional[int] = Query(default=None),
    status_filter: Optional[DocumentStatus] = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> list[DocumentListItem]:
    stmt = select(Document).order_by(Document.created_at.desc(), Document.id.desc())

    if client_id is not None:
        require_client_access(client_id, current_user, session)
        stmt = stmt.where(Document.client_id == client_id)
    else:
        accessible_ids = get_accessible_client_ids(current_user, session)
        if accessible_ids is not None:
            if not accessible_ids:
                return []
            stmt = stmt.where(Document.client_id.in_(accessible_ids))  # type: ignore[union-attr]

    if financial_year_id is not None:
        stmt = stmt.where(Document.financial_year_id == financial_year_id)
    if status_filter is not None:
        stmt = stmt.where(Document.status == status_filter)

    docs = session.exec(stmt.offset(offset).limit(limit)).all()
    if not docs:
        return []

    doc_ids = [d.id for d in docs if d.id is not None]
    invoices = session.exec(
        select(Invoice).where(Invoice.document_id.in_(doc_ids))  # type: ignore[union-attr]
    ).all()
    inv_by_doc = {inv.document_id: inv for inv in invoices}

    inv_ids = [inv.id for inv in invoices if inv.id is not None]
    error_counts: dict[int, int] = {}
    warning_counts: dict[int, int] = {}
    if inv_ids:
        vrs = session.exec(
            select(ValidationResult).where(
                ValidationResult.invoice_id.in_(inv_ids),  # type: ignore[union-attr]
                ValidationResult.passed == False,  # noqa: E712
            )
        ).all()
        for vr in vrs:
            if vr.severity == ValidationSeverity.ERROR:
                error_counts[vr.invoice_id] = error_counts.get(vr.invoice_id, 0) + 1
            else:
                warning_counts[vr.invoice_id] = warning_counts.get(vr.invoice_id, 0) + 1

    items: list[DocumentListItem] = []
    for doc in docs:
        inv = inv_by_doc.get(doc.id)  # type: ignore[arg-type]
        items.append(
            DocumentListItem(
                id=doc.id,  # type: ignore[arg-type]
                client_id=doc.client_id,
                financial_year_id=doc.financial_year_id,
                original_filename=doc.original_filename,
                mime_type=doc.mime_type,
                file_size_bytes=doc.file_size_bytes,
                extraction_method=doc.extraction_method,
                status=doc.status,
                created_at=doc.created_at,
                updated_at=doc.updated_at,
                invoice_id=inv.id if inv else None,
                supplier_name=inv.supplier_name if inv else None,
                supplier_gstin=inv.supplier_gstin if inv else None,
                invoice_number=inv.invoice_number if inv else None,
                invoice_date=inv.invoice_date if inv else None,
                total_amount=inv.total_amount if inv else None,
                is_duplicate=inv.is_duplicate if inv else False,
                error_count=error_counts.get(inv.id, 0) if inv and inv.id else 0,
                warning_count=warning_counts.get(inv.id, 0) if inv and inv.id else 0,
            )
        )
    return items


@router.get("/failed", response_model=list[FailedIngestionRead])
def list_failed_ingestions(
    client_id: Optional[int] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> list[FailedIngestionRead]:
    stmt = select(FailedIngestion).order_by(
        FailedIngestion.created_at.desc(), FailedIngestion.id.desc()
    )
    if client_id is not None:
        require_client_access(client_id, current_user, session)
        if current_user.role == UserRole.ADMIN:
            stmt = stmt.where(
                or_(
                    FailedIngestion.client_id == client_id,
                    FailedIngestion.client_id.is_(None),
                )
            )
        else:
            stmt = stmt.where(FailedIngestion.client_id == client_id)
    else:
        accessible_ids = get_accessible_client_ids(current_user, session)
        if accessible_ids is not None:
            if not accessible_ids:
                return []
            stmt = stmt.where(FailedIngestion.client_id.in_(accessible_ids))  # type: ignore[union-attr]
    rows = session.exec(stmt.limit(limit)).all()
    return [FailedIngestionRead.model_validate(r) for r in rows]


@router.get("/{document_id}/file")
def get_document_file(
    document_id: int,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> FileResponse:
    doc = session.get(Document, document_id)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id} not found.",
        )
    require_client_access(doc.client_id, current_user, session)

    upload_dir = get_upload_dir().resolve()
    file_path = (upload_dir / doc.stored_filename).resolve()
    if upload_dir not in file_path.parents or not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Stored file not found on disk.",
        )
    return FileResponse(
        path=file_path,
        media_type=doc.mime_type,
        filename=doc.original_filename,
        content_disposition_type="inline",
    )


@router.post(
    "/upload",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document(
    file: UploadFile = File(...),
    client_id: int = Form(...),
    financial_year_id: int = Form(...),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> DocumentUploadResponse:
    _validate_client_and_fy(client_id, financial_year_id, current_user, session)
    return await _ingest_single_file(
        file=file,
        client_id=client_id,
        financial_year_id=financial_year_id,
        user=current_user,
        session=session,
    )


@router.post(
    "/bulk-upload",
    response_model=BulkUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def bulk_upload_documents(
    files: list[UploadFile] = File(...),
    client_id: int = Form(...),
    financial_year_id: int = Form(...),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> BulkUploadResponse:
    _validate_client_and_fy(client_id, financial_year_id, current_user, session)
    if len(files) > MAX_BULK_FILES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"A bulk upload may contain at most {MAX_BULK_FILES} files.",
        )
    total_bytes = 0
    for upload in files:
        await upload.seek(0)
        content = await upload.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File '{Path(upload.filename or 'unknown').name}' exceeds the 20 MB limit.",
            )
        total_bytes += len(content)
        if total_bytes > MAX_BULK_TOTAL_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Bulk upload exceeds the 100 MB total size limit.",
            )
        await upload.seek(0)
    uploaded: list[DocumentUploadResponse] = []
    failed: list[BulkUploadFailure] = []

    for f in files:
        fname = Path(f.filename or "unknown").name
        try:
            res = await _ingest_single_file(
                file=f,
                client_id=client_id,
                financial_year_id=financial_year_id,
                user=current_user,
                session=session,
            )
            uploaded.append(res)
        except HTTPException as exc:
            failed.append(BulkUploadFailure(filename=fname, error=str(exc.detail)))
        except Exception:
            logger.exception("Unexpected bulk ingestion failure for %s", fname)
            try:
                session.rollback()
                session.add(
                    FailedIngestion(
                        client_id=client_id,
                        financial_year_id=financial_year_id,
                        filename=fname[:255],
                        source="upload",
                        error_message="Internal processing error; see server logs for details.",
                    )
                )
                session.commit()
            except Exception:
                session.rollback()
                logger.exception("Could not persist bulk ingestion failure for %s", fname)
            failed.append(BulkUploadFailure(filename=fname, error="File could not be processed due to an internal error."))

    return BulkUploadResponse(uploaded=uploaded, failed=failed)
