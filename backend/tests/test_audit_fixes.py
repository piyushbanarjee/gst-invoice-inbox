from datetime import date
from decimal import Decimal
import json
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
from app.models.entities import Client, DocumentStatus, FinancialYear, Invoice, LineItem
from app.services import extractor, gst_validator
from app.services.exporter import build_tally_xml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE_DIR = REPO_ROOT / "sample_data"
GROUND_TRUTH = json.loads((SAMPLE_DIR / "ground_truth.json").read_text(encoding="utf-8"))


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
        json={"email": "staff.c@ca-firm.local", "full_name": "Staff C", "password": "pw123", "role": "staff"},
    )
    assert u_resp.status_code == 201, u_resp.text
    uid = u_resp.json()["id"]

    m_resp = tc.post(
        f"/api/clients/{cid}/memberships",
        headers=admin_hdr,
        json={"user_id": uid},
    )
    assert m_resp.status_code == 201, m_resp.text

    staff_c_hdr = _login(tc, "staff.c@ca-firm.local", "pw123")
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
