from datetime import date
import json
import logging
import os
from pathlib import Path
import shutil
from uuid import uuid4

from sqlmodel import Session, select

from app.api.documents import EXT_MIME_MAP, get_upload_dir
from app.core.security import hash_password
from app.db.session import create_db_and_tables, engine
from app.models.entities import (
    AuditLog,
    Client,
    ClientMembership,
    Document,
    DocumentStatus,
    FinancialYear,
    User,
    UserRole,
    utcnow,
)
from app.services.gst_validator import compute_gstin_checksum
from app.services.pipeline import process_document

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
SAMPLE_DIR = Path(os.getenv("SAMPLE_DATA_DIR", str(REPO_ROOT / "sample_data")))
GROUND_TRUTH_PATH = SAMPLE_DIR / "ground_truth.json"


def _valid_gstin(prefix14: str) -> str:
    return prefix14 + compute_gstin_checksum(prefix14)


def _ingest_sample(
    session: Session,
    rel_path: str,
    client_id: int,
    fy_id: int,
    user_id: int,
    approve: bool = False,
) -> Document | None:
    src = SAMPLE_DIR / rel_path
    if not src.is_file():
        logger.warning("Sample file missing, skipping seed item: %s", src)
        return None
    ext = src.suffix.lower()
    upload_dir = get_upload_dir()
    stored_filename = f"{uuid4().hex}{ext}"
    dest = upload_dir / stored_filename
    shutil.copy2(src, dest)

    doc = Document(
        client_id=client_id,
        financial_year_id=fy_id,
        original_filename=src.name,
        stored_filename=stored_filename,
        mime_type=EXT_MIME_MAP.get(ext, "application/octet-stream"),
        file_size_bytes=dest.stat().st_size,
        status=DocumentStatus.QUEUED,
        uploaded_by=user_id,
    )
    session.add(doc)
    session.flush()
    invoice, _items, _vrs = process_document(
        session=session,
        document=doc,
        file_path=dest,
        user_id=user_id,
    )
    if approve and doc.status == DocumentStatus.EXTRACTED:
        old_status = doc.status.value
        doc.status = DocumentStatus.APPROVED
        doc.updated_at = utcnow()
        invoice.reviewed_by = user_id
        invoice.reviewed_at = utcnow()
        session.add(doc)
        session.add(invoice)
        session.add(
            AuditLog(
                client_id=client_id,
                invoice_id=invoice.id,
                user_id=user_id,
                action="invoice_approved",
                field_name="status",
                old_value=old_status,
                new_value=DocumentStatus.APPROVED.value,
            )
        )
        session.commit()
        session.refresh(doc)
    return doc


CLIENT_A_GSTIN = "07AAECM3344B1ZX"  # Metro Healthcare Clinics LLP
CLIENT_B_GSTIN = "29AAECK5566C1ZF"  # Kaveri Foods & Beverages


def _select_seed_samples() -> tuple[list[tuple[str, bool]], list[tuple[str, bool]]]:
    """Select 12 sample invoices whose buyer_gstin strictly matches each seeded client."""
    if not GROUND_TRUTH_PATH.is_file():
        return [], []
    gt = json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))

    def _for_buyer(buyer_gstin: str) -> list[dict]:
        return [e for e in gt if e["buyer_gstin"] == buyer_gstin]

    a_entries = _for_buyer(CLIENT_A_GSTIN)
    a_clean_pdfs = [e for e in a_entries if e["file_type"] == "pdf" and not e["planted_errors"]]
    a_clean_imgs = [e for e in a_entries if e["file_type"] == "image" and not e["planted_errors"]]

    dup_pdf = next(
        (e for e in a_entries if e["file_type"] == "pdf" and "DUPLICATE_INVOICE" in e["planted_errors"]),
        None,
    )
    dup_orig_path = dup_pdf["duplicate_of"] if dup_pdf else None

    client_a: list[tuple[str, bool]] = []
    if dup_orig_path:
        client_a.append((dup_orig_path, True))
        client_a.append((dup_pdf["relative_path"], False))

    for err in ("GSTIN_CHECKSUM", "TAX_SPLIT", "WRONG_TOTAL", "POS_MISMATCH"):
        match = next(
            (e for e in a_entries if e["file_type"] == "pdf" and err in e["planted_errors"]),
            None,
        )
        if match:
            client_a.append((match["relative_path"], False))

    a_remaining_clean = [e for e in a_clean_pdfs if e["relative_path"] != dup_orig_path]
    if a_remaining_clean:
        client_a.append((a_remaining_clean[0]["relative_path"], True))
    if len(a_remaining_clean) > 1:
        client_a.append((a_remaining_clean[1]["relative_path"], False))
    if a_clean_imgs:
        client_a.append((a_clean_imgs[0]["relative_path"], False))

    b_entries = _for_buyer(CLIENT_B_GSTIN)
    b_clean_pdfs = [e for e in b_entries if e["file_type"] == "pdf" and not e["planted_errors"]]
    b_clean_imgs = [e for e in b_entries if e["file_type"] == "image" and not e["planted_errors"]]

    client_b: list[tuple[str, bool]] = []
    if b_clean_pdfs:
        client_b.append((b_clean_pdfs[0]["relative_path"], True))
    if len(b_clean_pdfs) > 1:
        client_b.append((b_clean_pdfs[1]["relative_path"], False))
    if b_clean_imgs:
        client_b.append((b_clean_imgs[0]["relative_path"], False))

    return client_a, client_b


def seed_database(session: Session | None = None, load_samples: bool = True) -> bool:
    """Idempotently seed demo users, clients, memberships, FYs, and sample invoices."""
    owns_session = session is None
    if owns_session:
        session = Session(engine)

    try:
        assert session is not None
        if session.exec(select(User)).first() is not None:
            return False

        admin = User(
            email="admin@ca-firm.local",
            full_name="Firm Admin",
            password_hash=hash_password("admin123"),
            role=UserRole.ADMIN,
            must_change_password=True,
        )
        staff_a = User(
            email="staff.a@ca-firm.local",
            full_name="Ananya Sharma (Staff A)",
            password_hash=hash_password("staff123"),
            role=UserRole.STAFF,
            must_change_password=True,
        )
        staff_b = User(
            email="staff.b@ca-firm.local",
            full_name="Rohan Verma (Staff B)",
            password_hash=hash_password("staff123"),
            role=UserRole.STAFF,
            must_change_password=True,
        )
        client_a = Client(
            name="Client A - Metro Healthcare Clinics",
            gstin=CLIENT_A_GSTIN,
            state_code="07",
        )
        client_b = Client(
            name="Client B - Kaveri Foods",
            gstin=CLIENT_B_GSTIN,
            state_code="29",
        )
        session.add_all([admin, staff_a, staff_b, client_a, client_b])
        session.flush()

        session.add_all(
            [
                ClientMembership(user_id=staff_a.id, client_id=client_a.id),  # type: ignore[arg-type]
                ClientMembership(user_id=staff_b.id, client_id=client_b.id),  # type: ignore[arg-type]
            ]
        )
        fy_a = FinancialYear(
            client_id=client_a.id,  # type: ignore[arg-type]
            label="2026-27",
            start_date=date(2026, 4, 1),
            end_date=date(2027, 3, 31),
        )
        fy_b = FinancialYear(
            client_id=client_b.id,  # type: ignore[arg-type]
            label="2026-27",
            start_date=date(2026, 4, 1),
            end_date=date(2027, 3, 31),
        )
        session.add_all([fy_a, fy_b])
        session.commit()

        if load_samples:
            samples_a, samples_b = _select_seed_samples()
            for rel_path, approve in samples_a:
                _ingest_sample(
                    session,
                    rel_path,
                    client_a.id,  # type: ignore[arg-type]
                    fy_a.id,  # type: ignore[arg-type]
                    admin.id,  # type: ignore[arg-type]
                    approve=approve,
                )
            for rel_path, approve in samples_b:
                _ingest_sample(
                    session,
                    rel_path,
                    client_b.id,  # type: ignore[arg-type]
                    fy_b.id,  # type: ignore[arg-type]
                    admin.id,  # type: ignore[arg-type]
                    approve=approve,
                )
        logger.info("Seeded demo users, clients, memberships, and sample invoices.")
        return True
    finally:
        if owns_session and session is not None:
            session.close()


if __name__ == "__main__":
    create_db_and_tables()
    seeded = seed_database()
    print("Database seeded." if seeded else "Database already contains users; skipping seed.")
