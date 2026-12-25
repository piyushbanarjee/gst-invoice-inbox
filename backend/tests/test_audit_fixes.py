from datetime import date
from decimal import Decimal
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
from app.models.entities import AuditLog, Client, Document, DocumentStatus, FinancialYear, Invoice, LineItem, User
from app.services import extractor, gst_validator
from app.services.exporter import build_tally_xml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE_DIR = REPO_ROOT / "sample_data"
GROUND_TRUTH = json.loads((SAMPLE_DIR / "ground_truth.json").read_text(encoding="utf-8"))
TESTCLIENT_BACKEND_OPTIONS = {"use_uvloop": True} if importlib.util.find_spec("uvloop") else {}


def _valid_gstin(prefix14: str) -> str:
    return prefix14 + gst_validator.compute_gstin_checksum(prefix14)


def _client_a_entry(error_code: str | None = None) -> dict:
    if error_code is None:
        return next(
            e
            for e in GROUND_TRUTH
            if e["file_type"] == "pdf"
            and e["buyer_gstin"] == CLIENT_A_GSTIN
            and not e["planted_errors"]
        )
    return next(
        e
        for e in GROUND_TRUTH
        if e["file_type"] == "pdf"
        and e["buyer_gstin"] == CLIENT_A_GSTIN
        and error_code in e["planted_errors"]
    )


def _make_base_invoice(**overrides) -> tuple[Invoice, list[LineItem], Client, FinancialYear]:
    sup = _valid_gstin("27AAACA1234B1Z")
    buy = CLIENT_A_GSTIN
    client = Client(id=1, name="Client A", gstin=buy, state_code=buy[:2])
    fy = FinancialYear(
        id=1,
        client_id=1,
        label="2026-27",
        start_date=date(2026, 4, 1),
        end_date=date(2027, 3, 31),
    )
    defaults = dict(
        id=1,
        document_id=1,
        client_id=1,
        financial_year_id=1,
        supplier_name="Apex Supplies",
        supplier_gstin=sup,
        buyer_gstin=buy,
        invoice_number="INV/26-27/001",
        invoice_date=date(2026, 5, 1),
        place_of_supply="07-Delhi",
        taxable_value=Decimal("1000.00"),
        cgst_amount=Decimal("0.00"),
        sgst_amount=Decimal("0.00"),
        igst_amount=Decimal("180.00"),
        round_off=Decimal("0.00"),
        total_amount=Decimal("1180.00"),
    )
    defaults.update(overrides)
    inv = Invoice(**defaults)
    items = [
        LineItem(
            invoice_id=1,
            description="Service",
            hsn_sac="9983",
            quantity=Decimal("1.00"),
            unit_price=Decimal("1000.00"),
            taxable_amount=Decimal("1000.00"),
            gst_rate=Decimal("18.00"),
            line_total=Decimal("1180.00"),
        )
    ]
    return inv, items, client, fy


@pytest.fixture()
def api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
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
        with TestClient(app, backend_options=TESTCLIENT_BACKEND_OPTIONS) as tc:
            yield {
                "tc": tc,
                "session": session,
                "client_a_id": client_a.id,
                "fy_a_id": fy_a.id,
            }
        app.dependency_overrides.clear()


def _login(tc: TestClient, email: str, password: str) -> dict[str, str]:
    resp = tc.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_parse_at_rate_tax_line() -> None:
    text = (
        "Taxable Value: Rs. 1,000.00\n"
        "CGST @9% 90.00\n"
        "SGST (9%) Rs. 90.00\n"
        "IGST @ 18% : 0.00\n"
        "Total Amount: Rs. 1,180.00\n"
    )
    ext = extractor.parse_invoice_text(text, "pdf_text")
    assert ext.cgst_amount == Decimal("90.00")
    assert ext.sgst_amount == Decimal("90.00")
    assert ext.igst_amount == Decimal("0.00")


def test_missing_required_fields_fail_and_need_review() -> None:
    inv, items, client, fy = _make_base_invoice(invoice_number=None, invoice_date=None)
    results = gst_validator.validate_invoice(inv, items, client=client, financial_year=fy)
    failed = {(r.rule_code, r.field_name) for r in results if not r.passed and r.severity.value == "error"}
    assert ("REQUIRED_FIELDS", "invoice_number") in failed
    assert ("REQUIRED_FIELDS", "invoice_date") in failed
    assert ("FY_DATE_RANGE", "invoice_date") in failed


def test_fy_date_range_rejects_wrong_year() -> None:
    inv, items, client, fy = _make_base_invoice(invoice_date=date(2019, 6, 15))
    by_code = {r.rule_code: r for r in gst_validator.validate_invoice(inv, items, client=client, financial_year=fy)}
    assert not by_code["FY_DATE_RANGE"].passed


def test_buyer_gstin_checksum_and_client_match() -> None:
    bad_char = "0" if CLIENT_A_GSTIN[-1] != "0" else "1"
    inv, items, client, fy = _make_base_invoice(buyer_gstin=CLIENT_A_GSTIN[:14] + bad_char)
    by_code = {r.rule_code: r for r in gst_validator.validate_invoice(inv, items, client=client, financial_year=fy)}
    assert not by_code["BUYER_GSTIN_CHECKSUM"].passed
    assert not by_code["BUYER_GSTIN_MATCH"].passed

    other_valid_buyer = _valid_gstin("24AAECK9900E1Z")
    inv2, items2, client2, fy2 = _make_base_invoice(buyer_gstin=other_valid_buyer)
    by_code2 = {r.rule_code: r for r in gst_validator.validate_invoice(inv2, items2, client=client2, financial_year=fy2)}
    assert by_code2["BUYER_GSTIN_CHECKSUM"].passed
    assert not by_code2["BUYER_GSTIN_MATCH"].passed


def test_negative_taxable_value_fails() -> None:
    inv, items, client, fy = _make_base_invoice(taxable_value=Decimal("-500.00"))
    by_code = {r.rule_code: r for r in gst_validator.validate_invoice(inv, items, client=client, financial_year=fy)}
    assert not by_code["NON_NEGATIVE_AMOUNTS"].passed


def test_approve_blocked_with_409_on_failed_rules(api_env: dict) -> None:
    tc: TestClient = api_env["tc"]
    hdr = _login(tc, "staff.a@ca-firm.local", "staff123")
    bad = _client_a_entry("WRONG_TOTAL")
    up = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={
            "client_id": str(api_env["client_a_id"]),
            "financial_year_id": str(api_env["fy_a_id"]),
        },
        files={"file": ("bad.pdf", (SAMPLE_DIR / bad["relative_path"]).read_bytes(), "application/pdf")},
    )
    assert up.status_code == 201
    inv_id = up.json()["invoice"]["id"]
    assert up.json()["document"]["status"] == DocumentStatus.NEEDS_REVIEW.value

    approve_resp = tc.post(f"/api/invoices/{inv_id}/approve", headers=hdr)
    assert approve_resp.status_code == 409
    assert "GRAND_TOTAL" in approve_resp.json()["detail"]


def test_corrupt_pdf_returns_400_not_500(api_env: dict) -> None:
    tc: TestClient = api_env["tc"]
    hdr = _login(tc, "staff.a@ca-firm.local", "staff123")
    resp = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={
            "client_id": str(api_env["client_a_id"]),
            "financial_year_id": str(api_env["fy_a_id"]),
        },
        files={"file": ("corrupt.pdf", b"%PDF-1.4 totally broken bytes", "application/pdf")},
    )
    assert resp.status_code in (400, 422)


def test_blank_cgst_patch_returns_422_and_line_items_edit_logs(api_env: dict) -> None:
    tc: TestClient = api_env["tc"]
    hdr = _login(tc, "staff.a@ca-firm.local", "staff123")
    clean = _client_a_entry()
    up = tc.post(
        "/api/documents/upload",
        headers=hdr,
        data={
            "client_id": str(api_env["client_a_id"]),
            "financial_year_id": str(api_env["fy_a_id"]),
        },
        files={"file": ("clean.pdf", (SAMPLE_DIR / clean["relative_path"]).read_bytes(), "application/pdf")},
    )
    assert up.status_code == 201
    inv_id = up.json()["invoice"]["id"]

    # Blank string and null must both return 422 (never 500)
    assert tc.patch(f"/api/invoices/{inv_id}", headers=hdr, json={"cgst_amount": ""}).status_code == 422
    assert tc.patch(f"/api/invoices/{inv_id}", headers=hdr, json={"cgst_amount": None}).status_code == 422

    # Editing line items logs audit trail and re-runs LINE_TOTALS
    bad_items = [
        {
            "description": "Updated Item",
            "hsn_sac": "4819",
            "quantity": "2.00",
            "unit_price": "100.00",
            "taxable_amount": "200.00",
            "gst_rate": "18.00",
            "line_total": "999.00",  # wrong line total
        }
    ]
    patched = tc.patch(f"/api/invoices/{inv_id}", headers=hdr, json={"line_items": bad_items})
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert any(log["action"] == "line_items_updated" for log in body["audit_logs"])
    line_rule = next(r for r in body["validation_results"] if r["rule_code"] == "LINE_TOTALS")
    assert not line_rule["passed"]


def test_admin_client_fy_user_membership_endpoints(api_env: dict) -> None:
    tc: TestClient = api_env["tc"]
    admin_hdr = _login(tc, "admin@ca-firm.local", "admin123")
    staff_hdr = _login(tc, "staff.a@ca-firm.local", "staff123")

    new_gstin = _valid_gstin("24AAECS8899D1Z")
    # Staff forbidden
    assert tc.post("/api/clients", headers=staff_hdr, json={"name": "Nope", "gstin": new_gstin}).status_code == 403

    # Admin creates client, FY, staff user, and membership
    c_resp = tc.post("/api/clients", headers=admin_hdr, json={"name": "Client C", "gstin": new_gstin})
    assert c_resp.status_code == 201, c_resp.text
    cid = c_resp.json()["id"]
    assert c_resp.json()["state_code"] == "24"

    fy_resp = tc.post(
        f"/api/clients/{cid}/financial-years",
        headers=admin_hdr,
        json={"label": "2026-27", "start_date": "2026-04-01", "end_date": "2027-03-31"},
    )
    assert fy_resp.status_code == 201, fy_resp.text

    u_resp = tc.post(
        "/api/users",
        headers=admin_hdr,
        json={"email": "staff.c@ca-firm.local", "full_name": "Staff C", "password": "strong-pw-123", "role": "staff"},
    )
    assert u_resp.status_code == 201, u_resp.text
    uid = u_resp.json()["id"]

    m_resp = tc.post(
        f"/api/clients/{cid}/memberships",
        headers=admin_hdr,
        json={"user_id": uid},
    )
    assert m_resp.status_code == 201, m_resp.text

    staff_c_hdr = _login(tc, "staff.c@ca-firm.local", "strong-pw-123")
    assert [c["id"] for c in tc.get("/api/clients", headers=staff_c_hdr).json()] == [cid]


def test_tally_xml_balances_to_zero_and_excludes_duplicates() -> None:
    inv, _items, client, _fy = _make_base_invoice(
        taxable_value=Decimal("100.00"),
        cgst_amount=Decimal("9.00"),
        sgst_amount=Decimal("9.00"),
        igst_amount=Decimal("0.00"),
        round_off=Decimal("0.00"),
        total_amount=Decimal("118.40"),
        is_duplicate=False,
    )
    dup = inv.model_copy(update={"id": 2, "is_duplicate": True})
    unbalanced = inv.model_copy(update={"id": 3, "total_amount": Decimal("500.00")})

    xml_bytes = build_tally_xml([inv, dup, unbalanced], client)
    root = ET.fromstring(xml_bytes)

    stubs = root.findall("./BODY/IMPORTDATA/REQUESTDATA/TALLYMESSAGE/LEDGER")
    stub_names = {s.attrib["NAME"] for s in stubs}
    assert {"GST Purchases", "Input CGST", "Input SGST", "Input IGST", "Round Off"}.issubset(stub_names)

    vouchers = root.findall("./BODY/IMPORTDATA/REQUESTDATA/TALLYMESSAGE/VOUCHER")
    assert len(vouchers) == 1
    amounts = [Decimal(e.findtext("AMOUNT")) for e in vouchers[0].findall("ALLLEDGERENTRIES.LIST")]
    assert sum(amounts, Decimal("0.00")) == Decimal("0.00")


def test_grand_total_and_line_header_reconciliation() -> None:
    inv, items, client, fy = _make_base_invoice(total_amount=Decimal("1180.90"))
    rules = {r.rule_code: r for r in gst_validator.validate_invoice(inv, items, client=client, financial_year=fy)}
    assert not rules["GRAND_TOTAL"].passed
    inv, items, client, fy = _make_base_invoice(taxable_value=Decimal("900.00"))
    rules = {r.rule_code: r for r in gst_validator.validate_invoice(inv, items, client=client, financial_year=fy)}
    assert not rules["LINE_TO_HEADER_TAX"].passed


def test_normalized_duplicate_invoice_detection(api_env: dict) -> None:
    session: Session = api_env["session"]
    doc = Document(client_id=api_env["client_a_id"], financial_year_id=api_env["fy_a_id"], original_filename="dup.pdf", stored_filename="dup-test.pdf", mime_type="application/pdf", file_size_bytes=5, uploaded_by=1)
    session.add(doc); session.flush()
    inv, _items, _client, _fy = _make_base_invoice(invoice_number="INV 001", client_id=doc.client_id, financial_year_id=doc.financial_year_id, document_id=doc.id)
    inv.id = None
    session.add(inv)
    session.flush()
    other_doc = Document(client_id=doc.client_id, financial_year_id=doc.financial_year_id, original_filename="dup2.pdf", stored_filename="dup-test2.pdf", mime_type="application/pdf", file_size_bytes=5, uploaded_by=1)
    session.add(other_doc); session.flush()
    candidate = inv.model_copy(update={"id": None, "document_id": other_doc.id, "invoice_number": "inv-001"})
    rule = next(r for r in gst_validator.validate_invoice(candidate, [], session=session) if r.rule_code == "DUPLICATE_INVOICE")
    assert not rule.passed


def test_reviewed_invoice_requires_reopen_and_logs_reason(api_env: dict) -> None:
    session: Session = api_env["session"]
    user = session.exec(select(User).where(User.email == "staff.a@ca-firm.local")).one()
    doc = Document(client_id=api_env["client_a_id"], financial_year_id=api_env["fy_a_id"], original_filename="locked.pdf", stored_filename="locked-test.pdf", mime_type="application/pdf", file_size_bytes=5, status=DocumentStatus.APPROVED, uploaded_by=user.id)
    session.add(doc); session.flush()
    inv, _, _, _ = _make_base_invoice(id=None, document_id=doc.id, client_id=doc.client_id, financial_year_id=doc.financial_year_id)
    session.add(inv); session.commit(); session.refresh(inv)
    hdr = _login(api_env["tc"], user.email, "staff123")
    tc: TestClient = api_env["tc"]
    assert tc.patch(f"/api/invoices/{inv.id}", headers=hdr, json={"supplier_name": "Changed"}).status_code == 409
    reopened = tc.post(f"/api/invoices/{inv.id}/reopen", headers=hdr, json={"reason": "Correct supplier details"})
    assert reopened.status_code == 200
    assert any(log["action"] == "invoice_reopened" and "Correct supplier details" in (log["new_value"] or "") for log in reopened.json()["audit_logs"])
    assert tc.patch(f"/api/invoices/{inv.id}", headers=hdr, json={"supplier_name": "Changed"}).status_code == 200


def test_admin_cannot_deactivate_self_or_last_active_admin(api_env: dict) -> None:
    from fastapi import HTTPException

    from app.api.auth import update_user
    from app.models.entities import UserRole
    from app.schemas.api import UserUpdateRequest

    tc: TestClient = api_env["tc"]
    admin_hdr = _login(tc, "admin@ca-firm.local", "admin123")
    users = tc.get("/api/users", headers=admin_hdr).json()
    admin = next(u for u in users if u["role"] == "admin")

    self_resp = tc.patch(
        f"/api/users/{admin['id']}",
        headers=admin_hdr,
        json={"is_active": False},
    )
    assert self_resp.status_code == 409
    assert "own account" in self_resp.json()["detail"]
    refreshed = tc.get("/api/users", headers=admin_hdr).json()
    assert next(u for u in refreshed if u["id"] == admin["id"])["is_active"] is True

    # Another admin can be deactivated while the current admin keeps access.
    second = tc.post(
        "/api/users",
        headers=admin_hdr,
        json={
            "email": "second.admin@ca-firm.local",
            "full_name": "Second Admin",
            "password": "SecondAdminPass!1",
            "role": "admin",
        },
    )
    assert second.status_code == 201, second.text
    deact = tc.patch(
        f"/api/users/{second.json()['id']}",
        headers=admin_hdr,
        json={"is_active": False},
    )
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False

    # The last active admin guard is enforced even without the self-check path.
    session: Session = api_env["session"]
    external_admin = User(
        email="external@local",
        full_name="External Admin",
        password_hash="x",
        role=UserRole.ADMIN,
        is_active=True,
    )
    with pytest.raises(HTTPException) as exc:
        update_user(
            admin["id"],
            UserUpdateRequest(is_active=False),
            current_admin=external_admin,
            session=session,
        )
    assert exc.value.status_code == 409
    assert "last active admin" in exc.value.detail


def test_fake_pdf_rejected_and_admin_can_deactivate_user(api_env: dict) -> None:
    tc: TestClient = api_env["tc"]
    admin_hdr = _login(tc, "admin@ca-firm.local", "admin123")
    staff_hdr = _login(tc, "staff.a@ca-firm.local", "staff123")
    invalid = tc.post("/api/documents/upload", headers=staff_hdr, data={"client_id": str(api_env["client_a_id"]), "financial_year_id": str(api_env["fy_a_id"])}, files={"file": ("fake.pdf", b"not pdf", "application/pdf")})
    assert invalid.status_code == 400
    uid = tc.get("/api/users", headers=admin_hdr).json()[1]["id"]
    updated = tc.patch(f"/api/users/{uid}", headers=admin_hdr, json={"is_active": False})
    assert updated.status_code == 200
    assert tc.post("/api/auth/login", json={"email": updated.json()["email"], "password": "staff123"}).status_code == 401


def test_financial_year_label_must_match_dates(api_env: dict) -> None:
    hdr = _login(api_env["tc"], "admin@ca-firm.local", "admin123")
    resp = api_env["tc"].post(f"/api/clients/{api_env['client_a_id']}/financial-years", headers=hdr, json={"label": "2025-26", "start_date": "2026-04-01", "end_date": "2027-03-31"})
    assert resp.status_code == 422
