import csv
from datetime import date
from decimal import Decimal
import io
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
from app.models.entities import (
    Client,
    DocumentStatus,
    FinancialYear,
    Invoice,
    LineItem,
    User,
    ValidationSeverity,
)
from app.services import gst_validator
from app.services.exporter import build_csv, build_monthly_register, build_monthly_register_csv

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


def test_pos_mismatch_is_overridable_warning_with_audit_log(env: dict) -> None:
    tc: TestClient = env["tc"]
    hdr = _login_staff_a(tc)
    cid = env["client_a_id"]
    fy_id = env["fy_a_id"]

    up = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={"client_id": str(cid), "financial_year_id": str(fy_id)},
        files={"file": ("clean.pdf", _clean_client_a_pdf(), "application/pdf")},
    )
    assert up.status_code == 201
    inv_id = up.json()["invoice"]["id"]
    inv_data = up.json()["invoice"]

    # Switch POS to Karnataka (bill-to/ship-to) and align IGST with supplier != POS
    sup_state = inv_data["supplier_gstin"][:2]
    total_tax = (
        Decimal(inv_data["cgst_amount"])
        + Decimal(inv_data["sgst_amount"])
        + Decimal(inv_data["igst_amount"])
    )
    patch_body: dict[str, str] = {"place_of_supply": "29-Karnataka"}
    if sup_state == "29":
        half = (total_tax / Decimal("2")).quantize(Decimal("0.01"))
        patch_body.update(cgst_amount=f"{half:.2f}", sgst_amount=f"{total_tax - half:.2f}", igst_amount="0.00")
    else:
        patch_body.update(cgst_amount="0.00", sgst_amount="0.00", igst_amount=f"{total_tax:.2f}")

    patched = tc.patch(f"/api/invoices/{inv_id}", headers=hdr, json=patch_body)
    assert patched.status_code == 200, patched.text
    pos_rule = next(r for r in patched.json()["validation_results"] if r["rule_code"] == "POS_MISMATCH")
    assert not pos_rule["passed"]
    assert pos_rule["severity"] == ValidationSeverity.WARNING.value

    # Approval without override reason is blocked
    blocked = tc.post(f"/api/invoices/{inv_id}/approve", headers=hdr)
    assert blocked.status_code == 409
    assert "POS_MISMATCH" in blocked.json()["detail"]

    # Approval WITH override reason succeeds and logs to AuditLog
    approved = tc.post(
        f"/api/invoices/{inv_id}/approve",
        headers=hdr,
        json={"pos_override_reason": "Bill-to Delhi, ship-to Bengaluru warehouse"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["document"]["status"] == DocumentStatus.APPROVED.value
    assert any(
        log["action"] == "pos_override"
        and log["new_value"] == "Bill-to Delhi, ship-to Bengaluru warehouse"
        for log in approved.json()["audit_logs"]
    )


def test_approval_requires_supplier_name_and_zero_line_item_confirmation(env: dict) -> None:
    tc: TestClient = env["tc"]
    hdr = _login_staff_a(tc)
    cid = env["client_a_id"]
    fy_id = env["fy_a_id"]

    up = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={"client_id": str(cid), "financial_year_id": str(fy_id)},
        files={"file": ("clean.pdf", _clean_client_a_pdf(), "application/pdf")},
    )
    assert up.status_code == 201
    inv_id = up.json()["invoice"]["id"]

    # Blank supplier_name blocks approval
    tc.patch(f"/api/invoices/{inv_id}", headers=hdr, json={"supplier_name": "   "})
    r_sup = tc.post(f"/api/invoices/{inv_id}/approve", headers=hdr)
    assert r_sup.status_code == 409
    assert "supplier_name" in r_sup.json()["detail"]

    # Restore supplier_name and clear line_items -> unconfirmed approval blocked
    tc.patch(
        f"/api/invoices/{inv_id}",
        headers=hdr,
        json={"supplier_name": "Verified Supplier Pvt Ltd", "line_items": []},
    )
    r_no_confirm = tc.post(f"/api/invoices/{inv_id}/approve", headers=hdr)
    assert r_no_confirm.status_code == 409
    assert "confirm_no_line_items" in r_no_confirm.json()["detail"]

    # Explicit confirmation succeeds and writes AuditLog entry
    r_confirmed = tc.post(
        f"/api/invoices/{inv_id}/approve",
        headers=hdr,
        json={"confirm_no_line_items": True},
    )
    assert r_confirmed.status_code == 200, r_confirmed.text
    assert r_confirmed.json()["document"]["status"] == DocumentStatus.APPROVED.value
    assert any(
        log["action"] == "no_line_items_confirmed"
        for log in r_confirmed.json()["audit_logs"]
    )


def test_line_to_header_tax_tolerates_multiline_rounding() -> None:
    sup = "27AAACA1234B1Z" + gst_validator.compute_gstin_checksum("27AAACA1234B1Z")
    buy = CLIENT_A_GSTIN
    # 5 lines each with 0.02 rounding variance => 0.10 total (within 5 * 0.02 tolerance)
    items = [
        LineItem(
            invoice_id=1,
            description=f"Item {i}",
            hsn_sac="4819",
            quantity=Decimal("1.00"),
            unit_price=Decimal("100.00"),
            taxable_amount=Decimal("100.00"),
            gst_rate=Decimal("18.00"),
            line_total=Decimal("118.00"),
        )
        for i in range(5)
    ]
    inv = Invoice(
        id=1,
        document_id=1,
        client_id=1,
        financial_year_id=1,
        supplier_name="Rounding Supplier",
        supplier_gstin=sup,
        buyer_gstin=buy,
        invoice_number="INV-RND-1",
        invoice_date=date(2026, 5, 1),
        place_of_supply="07-Delhi",
        taxable_value=Decimal("500.00"),
        cgst_amount=Decimal("0.00"),
        sgst_amount=Decimal("0.00"),
        igst_amount=Decimal("90.10"),
        round_off=Decimal("-0.10"),
        total_amount=Decimal("590.00"),
    )
    res = next(r for r in gst_validator.validate_invoice(inv, items) if r.rule_code == "LINE_TO_HEADER_TAX")
    assert res.passed


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r"])
def test_csv_formula_injection_cells_are_escaped(prefix: str) -> None:
    inv = Invoice(
        id=1,
        document_id=1,
        client_id=1,
        financial_year_id=1,
        supplier_name=f"{prefix}HYPERLINK(\"http://evil\")",
        supplier_gstin="27AAACA1234B1ZY",
        buyer_gstin=CLIENT_A_GSTIN,
        invoice_number=f"{prefix}INV1",
        invoice_date=date(2026, 6, 1),
        place_of_supply=f"{prefix}07-Delhi",
        taxable_value=Decimal("100.00"),
        cgst_amount=Decimal("0.00"),
        sgst_amount=Decimal("0.00"),
        igst_amount=Decimal("18.00"),
        round_off=Decimal("-0.41"),
        total_amount=Decimal("117.59"),
    )
    csv_text = build_csv([inv])
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert rows[0]["supplier_name"].startswith("'")
    assert rows[0]["invoice_number"].startswith("'")
    assert rows[0]["place_of_supply"].startswith("'")
    # Numeric negative round_off stays unquoted/numeric
    assert rows[0]["round_off"] == "-0.41"

    reg = build_monthly_register([inv], client_id=1, financial_year_id=1)
    reg_csv = build_monthly_register_csv(reg)
    reg_rows = list(csv.DictReader(io.StringIO(reg_csv)))
    assert reg_rows[0]["month"] == "2026-06"
