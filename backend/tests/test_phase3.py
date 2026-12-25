import csv
from decimal import Decimal
import io
import json
import importlib.util
from pathlib import Path
from typing import Generator
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app.db.seed import CLIENT_A_GSTIN, seed_database
from app.db.session import get_session
from app.main import app
from app.models.entities import Client, FinancialYear, User

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE_DIR = REPO_ROOT / "sample_data"
GROUND_TRUTH = json.loads((SAMPLE_DIR / "ground_truth.json").read_text(encoding="utf-8"))
TESTCLIENT_BACKEND_OPTIONS = {"use_uvloop": True} if importlib.util.find_spec("uvloop") else {}


def _clean_pdfs(buyer_gstin: str | None = None) -> list[dict]:
    return [
        e
        for e in GROUND_TRUTH
        if e["file_type"] == "pdf"
        and not e["planted_errors"]
        and (buyer_gstin is None or e["buyer_gstin"] == buyer_gstin)
    ]


def _error_pdf(code: str, buyer_gstin: str | None = None) -> dict:
    return next(
        e
        for e in GROUND_TRUTH
        if e["file_type"] == "pdf"
        and code in e["planted_errors"]
        and (buyer_gstin is None or e["buyer_gstin"] == buyer_gstin)
    )


@pytest.fixture()
def phase3_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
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
        assert seed_database(session=session, load_samples=False) is True
        # Second call must be idempotent no-op
        assert seed_database(session=session, load_samples=False) is False
        for u in session.exec(select(User)).all():
            u.must_change_password = False
            session.add(u)
        session.commit()

        clients = session.exec(select(Client).order_by(Client.name)).all()
        client_a, client_b = clients[0], clients[1]
        fy_a = session.exec(
            select(FinancialYear).where(FinancialYear.client_id == client_a.id)
        ).one()
        fy_b = session.exec(
            select(FinancialYear).where(FinancialYear.client_id == client_b.id)
        ).one()

        def _override() -> Generator[Session, None, None]:
            yield session

        app.dependency_overrides[get_session] = _override
        with TestClient(app, backend_options=TESTCLIENT_BACKEND_OPTIONS) as tc:
            yield {
                "tc": tc,
                "session": session,
                "client_a_id": client_a.id,
                "fy_a_id": fy_a.id,
                "client_b_id": client_b.id,
                "fy_b_id": fy_b.id,
            }
        app.dependency_overrides.clear()


def _login(tc: TestClient, email: str, password: str) -> dict[str, str]:
    resp = tc.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_auth_and_strict_per_client_isolation(phase3_env: dict) -> None:
    tc: TestClient = phase3_env["tc"]
    ca_id = phase3_env["client_a_id"]
    fy_a_id = phase3_env["fy_a_id"]
    cb_id = phase3_env["client_b_id"]
    fy_b_id = phase3_env["fy_b_id"]

    # Unauthenticated request rejected
    assert tc.get("/api/clients").status_code == 401
    assert tc.post("/api/auth/login", json={"email": "admin@ca-firm.local", "password": "wrong"}).status_code == 401

    admin_hdr = _login(tc, "admin@ca-firm.local", "admin123")
    staff_a_hdr = _login(tc, "staff.a@ca-firm.local", "staff123")

    assert tc.get("/api/auth/me", headers=staff_a_hdr).json()["role"] == "staff"
    assert len(tc.get("/api/clients", headers=admin_hdr).json()) == 2
    staff_a_clients = tc.get("/api/clients", headers=staff_a_hdr).json()
    assert [c["id"] for c in staff_a_clients] == [ca_id]

    # Seed one invoice in Client B using admin
    clean_b = _clean_pdfs()[0]
    b_bytes = (SAMPLE_DIR / clean_b["relative_path"]).read_bytes()
    up_b = tc.post(
        "/api/documents/upload",
        headers=admin_hdr,
        data={"client_id": str(cb_id), "financial_year_id": str(fy_b_id)},
        files={"file": ("b.pdf", b_bytes, "application/pdf")},
    )
    assert up_b.status_code == 201
    doc_b_id = up_b.json()["document"]["id"]
    inv_b_id = up_b.json()["invoice"]["id"]

    # Staff A MUST get 403 on every Client B resource
    assert tc.get(f"/api/clients/{cb_id}/financial-years", headers=staff_a_hdr).status_code == 403
    assert tc.get(f"/api/dashboard/summary?client_id={cb_id}", headers=staff_a_hdr).status_code == 403
    assert tc.get(f"/api/documents?client_id={cb_id}", headers=staff_a_hdr).status_code == 403
    assert tc.get(f"/api/documents/{doc_b_id}/file", headers=staff_a_hdr).status_code == 403
    assert tc.get(f"/api/invoices/{inv_b_id}", headers=staff_a_hdr).status_code == 403
    assert tc.patch(f"/api/invoices/{inv_b_id}", headers=staff_a_hdr, json={"supplier_name": "Hack"}).status_code == 403
    assert tc.post(f"/api/invoices/{inv_b_id}/approve", headers=staff_a_hdr).status_code == 403
    assert tc.post(f"/api/invoices/{inv_b_id}/reject", headers=staff_a_hdr).status_code == 403
    assert tc.get(f"/api/audit-logs?client_id={cb_id}", headers=staff_a_hdr).status_code == 403
    assert tc.get(f"/api/exports/csv?client_id={cb_id}&financial_year_id={fy_b_id}", headers=staff_a_hdr).status_code == 403
    assert tc.get(f"/api/exports/tally-xml?client_id={cb_id}&financial_year_id={fy_b_id}", headers=staff_a_hdr).status_code == 403
    assert tc.get(f"/api/exports/monthly-register?client_id={cb_id}&financial_year_id={fy_b_id}", headers=staff_a_hdr).status_code == 403

    # Staff A can still access Client A
    assert tc.get(f"/api/dashboard/summary?client_id={ca_id}&financial_year_id={fy_a_id}", headers=staff_a_hdr).status_code == 200


def test_edit_creates_audit_logs_and_revalidates(phase3_env: dict) -> None:
    tc: TestClient = phase3_env["tc"]
    ca_id = phase3_env["client_a_id"]
    fy_a_id = phase3_env["fy_a_id"]
    staff_a_hdr = _login(tc, "staff.a@ca-firm.local", "staff123")

    bad_entry = _error_pdf("WRONG_TOTAL", CLIENT_A_GSTIN)
    bad_bytes = (SAMPLE_DIR / bad_entry["relative_path"]).read_bytes()
    up = tc.post(
        "/api/documents/upload",
        headers=staff_a_hdr,
        data={"client_id": str(ca_id), "financial_year_id": str(fy_a_id)},
        files={"file": ("wrong_total.pdf", bad_bytes, "application/pdf")},
    )
    assert up.status_code == 201
    inv_id = up.json()["invoice"]["id"]
    old_total = Decimal(up.json()["invoice"]["total_amount"])
    assert up.json()["document"]["status"] == "needs_review"

    correct_total = (
        Decimal(bad_entry["taxable_value"])
        + Decimal(bad_entry["cgst_amount"])
        + Decimal(bad_entry["sgst_amount"])
        + Decimal(bad_entry["igst_amount"])
        + Decimal(bad_entry["round_off"])
    )
    patch = tc.patch(
        f"/api/invoices/{inv_id}",
        headers=staff_a_hdr,
        json={"total_amount": f"{correct_total:.2f}", "supplier_name": "Corrected Supplier"},
    )
    assert patch.status_code == 200, patch.text
    body = patch.json()
    assert body["document"]["status"] == "extracted"
    assert all(r["passed"] for r in body["validation_results"] if r["severity"] == "error")

    field_logs = {log["field_name"]: log for log in body["audit_logs"] if log["action"] == "field_updated"}
    assert "total_amount" in field_logs
    assert field_logs["total_amount"]["old_value"] == f"{old_total:.2f}"
    assert field_logs["total_amount"]["new_value"] == f"{correct_total:.2f}"
    assert "supplier_name" in field_logs
    assert field_logs["supplier_name"]["new_value"] == "Corrected Supplier"

    # Approve and verify audit log
    approved = tc.post(f"/api/invoices/{inv_id}/approve", headers=staff_a_hdr)
    assert approved.status_code == 200
    assert approved.json()["document"]["status"] == "approved"
    assert approved.json()["invoice"]["reviewed_by"] is not None
    assert any(l["action"] == "invoice_approved" for l in approved.json()["audit_logs"])


def test_bulk_upload_and_approved_exports(phase3_env: dict) -> None:
    tc: TestClient = phase3_env["tc"]
    ca_id = phase3_env["client_a_id"]
    fy_a_id = phase3_env["fy_a_id"]
    staff_a_hdr = _login(tc, "staff.a@ca-firm.local", "staff123")

    cleans = _clean_pdfs(CLIENT_A_GSTIN)[:3]
    files = [
        ("files", (f"inv_{i}.pdf", (SAMPLE_DIR / e["relative_path"]).read_bytes(), "application/pdf"))
        for i, e in enumerate(cleans)
    ]
    files.append(("files", ("bad.txt", b"not a pdf", "text/plain")))

    bulk = tc.post(
        "/api/documents/bulk-upload",
        headers=staff_a_hdr,
        data={"client_id": str(ca_id), "financial_year_id": str(fy_a_id)},
        files=files,
    )
    assert bulk.status_code == 201, bulk.text
    assert len(bulk.json()["uploaded"]) == 3
    assert len(bulk.json()["failed"]) == 1

    # Approve first 2 invoices, reject 3rd
    inv_ids = [u["invoice"]["id"] for u in bulk.json()["uploaded"]]
    assert tc.post(f"/api/invoices/{inv_ids[0]}/approve", headers=staff_a_hdr).status_code == 200
    assert tc.post(f"/api/invoices/{inv_ids[1]}/approve", headers=staff_a_hdr).status_code == 200
    assert tc.post(f"/api/invoices/{inv_ids[2]}/reject", headers=staff_a_hdr).status_code == 200

    approved_entries = cleans[:2]
    exp_taxable = sum((Decimal(e["taxable_value"]) for e in approved_entries), Decimal("0.00"))
    exp_total = sum((Decimal(e["total_amount"]) for e in approved_entries), Decimal("0.00"))

    # CSV export includes ONLY the 2 approved invoices
    csv_resp = tc.get(
        f"/api/exports/csv?client_id={ca_id}&financial_year_id={fy_a_id}",
        headers=staff_a_hdr,
    )
    assert csv_resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_resp.text)))
    assert len(rows) == 2
    assert sum((Decimal(r["total_amount"]) for r in rows), Decimal("0.00")) == exp_total

    # Tally XML parses cleanly with ElementTree and has 2 VOUCHER elements
    xml_resp = tc.get(
        f"/api/exports/tally-xml?client_id={ca_id}&financial_year_id={fy_a_id}",
        headers=staff_a_hdr,
    )
    assert xml_resp.status_code == 200
    root = ET.fromstring(xml_resp.content)
    assert root.tag == "ENVELOPE"
    vouchers = root.findall("./BODY/IMPORTDATA/REQUESTDATA/TALLYMESSAGE/VOUCHER")
    assert len(vouchers) == 2

    # Monthly register JSON & CSV match exact Decimal sums
    reg_resp = tc.get(
        f"/api/exports/monthly-register?client_id={ca_id}&financial_year_id={fy_a_id}",
        headers=staff_a_hdr,
    )
    assert reg_resp.status_code == 200
    reg = reg_resp.json()
    assert reg["grand_total"]["invoice_count"] == 2
    assert Decimal(reg["grand_total"]["taxable_value"]) == exp_taxable
    assert Decimal(reg["grand_total"]["total_amount"]) == exp_total

    reg_csv = tc.get(
        f"/api/exports/monthly-register?client_id={ca_id}&financial_year_id={fy_a_id}&format=csv",
        headers=staff_a_hdr,
    )
    assert reg_csv.status_code == 200
    assert "TOTAL" in reg_csv.text
