from decimal import Decimal
import json
from pathlib import Path
from typing import Generator

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app.db.seed import CLIENT_A_GSTIN, seed_database
from app.db.session import get_session
from app.main import app
from app.models.entities import Client, Document, DocumentStatus, FinancialYear, Invoice, User

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE_DIR = REPO_ROOT / "sample_data"
GROUND_TRUTH = json.loads((SAMPLE_DIR / "ground_truth.json").read_text(encoding="utf-8"))


def _clean_client_a_pdf() -> bytes:
    entry = next(
        e
        for e in GROUND_TRUTH
        if e["file_type"] == "pdf"
        and e["buyer_gstin"] == CLIENT_A_GSTIN
        and not e["planted_errors"]
    )
    return (SAMPLE_DIR / entry["relative_path"]).read_bytes()


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("SEED_ON_STARTUP", "false")
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn, _rec) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session=session, load_samples=False)
        for u in session.exec(select(User)).all():
            u.must_change_password = False
            session.add(u)
        session.commit()
        client_a = session.exec(select(Client).where(Client.gstin == CLIENT_A_GSTIN)).one()
        fy_a = session.exec(select(FinancialYear).where(FinancialYear.client_id == client_a.id)).one()

        def _override() -> Generator[Session, None, None]:
            yield session

        app.dependency_overrides[get_session] = _override
        with TestClient(app) as tc:
            yield {
                "tc": tc,
                "session": session,
                "client_a_id": client_a.id,
                "fy_a_id": fy_a.id,
            }
        app.dependency_overrides.clear()


def _login_staff_a(tc: TestClient) -> dict[str, str]:
    resp = tc.post(
        "/api/auth/login",
        json={"email": "staff.a@ca-firm.local", "password": "staff123"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_duplicate_only_flags_later_upload_and_preserves_original_export(env: dict) -> None:
    tc: TestClient = env["tc"]
    hdr = _login_staff_a(tc)
    cid = env["client_a_id"]
    fy_id = env["fy_a_id"]
    pdf_bytes = _clean_client_a_pdf()

    # Upload original and approve it
    up1 = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={"client_id": str(cid), "financial_year_id": str(fy_id)},
        files={"file": ("orig.pdf", pdf_bytes, "application/pdf")},
    )
    assert up1.status_code == 201
    inv1_id = up1.json()["invoice"]["id"]
    assert tc.post(f"/api/invoices/{inv1_id}/approve", headers=hdr).status_code == 200

    # Upload duplicate later — only the later upload should be flagged
    up2 = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={"client_id": str(cid), "financial_year_id": str(fy_id)},
        files={"file": ("dup.pdf", pdf_bytes, "application/pdf")},
    )
    assert up2.status_code == 201
    assert up2.json()["invoice"]["is_duplicate"] is True
    assert up2.json()["document"]["status"] == DocumentStatus.NEEDS_REVIEW.value

    # Original remains approved and exportable
    orig = tc.get(f"/api/invoices/{inv1_id}", headers=hdr).json()
    assert orig["document"]["status"] == DocumentStatus.APPROVED.value
    assert orig["invoice"]["is_duplicate"] is False

    reg = tc.get(
        f"/api/exports/monthly-register?client_id={cid}&financial_year_id={fy_id}",
        headers=hdr,
    ).json()
    assert reg["approved_count"] == 1
    assert reg["exported_count"] == 1
    assert reg["excluded_count"] == 0
    assert reg["grand_total"]["invoice_count"] == 1


def test_rejected_invoice_ignored_for_duplicate_detection(env: dict) -> None:
    tc: TestClient = env["tc"]
    hdr = _login_staff_a(tc)
    cid = env["client_a_id"]
    fy_id = env["fy_a_id"]
    pdf_bytes = _clean_client_a_pdf()

    up1 = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={"client_id": str(cid), "financial_year_id": str(fy_id)},
        files={"file": ("first.pdf", pdf_bytes, "application/pdf")},
    )
    inv1_id = up1.json()["invoice"]["id"]
    assert tc.post(f"/api/invoices/{inv1_id}/reject", headers=hdr).status_code == 200

    # Re-uploading after rejection should NOT be flagged as duplicate
    up2 = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={"client_id": str(cid), "financial_year_id": str(fy_id)},
        files={"file": ("reupload.pdf", pdf_bytes, "application/pdf")},
    )
    assert up2.status_code == 201
    assert up2.json()["invoice"]["is_duplicate"] is False
    assert up2.json()["document"]["status"] == DocumentStatus.EXTRACTED.value


def test_export_exclusions_visibility_and_counts_match(env: dict) -> None:
    tc: TestClient = env["tc"]
    session: Session = env["session"]
    hdr = _login_staff_a(tc)
    cid = env["client_a_id"]
    fy_id = env["fy_a_id"]
    pdf_bytes = _clean_client_a_pdf()

    # Upload & approve clean invoice
    up1 = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={"client_id": str(cid), "financial_year_id": str(fy_id)},
        files={"file": ("clean.pdf", pdf_bytes, "application/pdf")},
    )
    inv1_id = up1.json()["invoice"]["id"]
    assert tc.post(f"/api/invoices/{inv1_id}/approve", headers=hdr).status_code == 200

    # Upload a duplicate and force its DB status to APPROVED to simulate stale/legacy data
    up2 = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={"client_id": str(cid), "financial_year_id": str(fy_id)},
        files={"file": ("stale_dup.pdf", pdf_bytes, "application/pdf")},
    )
    inv2_id = up2.json()["invoice"]["id"]
    inv2 = session.get(Invoice, inv2_id)
    doc2 = session.get(Document, inv2.document_id)
    doc2.status = DocumentStatus.APPROVED
    inv2.total_amount = inv2.total_amount + Decimal("100.00")
    session.add(doc2)
    session.add(inv2)
    session.commit()

    # Monthly register JSON
    reg = tc.get(
        f"/api/exports/monthly-register?client_id={cid}&financial_year_id={fy_id}",
        headers=hdr,
    ).json()
    assert reg["approved_count"] == 2
    assert reg["exported_count"] == 1
    assert reg["excluded_count"] == 1
    assert reg["approved_count"] == reg["exported_count"] + reg["excluded_count"]
    ex = reg["excluded_invoices"][0]
    assert ex["invoice_id"] == inv2_id
    assert "DUPLICATE_INVOICE" in ex["reasons"]
    assert "GRAND_TOTAL" in ex["reasons"]

    # CSV headers & metadata mode
    csv_resp = tc.get(
        f"/api/exports/csv?client_id={cid}&financial_year_id={fy_id}",
        headers=hdr,
    )
    assert csv_resp.status_code == 200
    assert csv_resp.headers["X-Approved-Count"] == "2"
    assert csv_resp.headers["X-Exported-Count"] == "1"
    assert csv_resp.headers["X-Excluded-Count"] == "1"
    hdr_excluded = json.loads(csv_resp.headers["X-Excluded-Invoices"])
    assert len(hdr_excluded) == 1 and hdr_excluded[0]["invoice_id"] == inv2_id

    csv_meta = tc.get(
        f"/api/exports/csv?client_id={cid}&financial_year_id={fy_id}&include_metadata=true",
        headers=hdr,
    ).json()
    assert csv_meta["approved_count"] == 2
    assert csv_meta["exported_count"] == 1
    assert csv_meta["excluded_count"] == 1

    # Tally XML headers & metadata mode
    xml_meta = tc.get(
        f"/api/exports/tally-xml?client_id={cid}&financial_year_id={fy_id}&include_metadata=true",
        headers=hdr,
    ).json()
    assert xml_meta["approved_count"] == 2
    assert xml_meta["exported_count"] == 1
    assert xml_meta["excluded_count"] == 1
    assert any("UNBALANCED_TALLY_VOUCHER" in r for r in xml_meta["excluded_invoices"][0]["reasons"])
