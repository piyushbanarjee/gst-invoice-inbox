from datetime import date
from decimal import Decimal
import json
import importlib.util
from pathlib import Path
from typing import Generator

from fastapi.testclient import TestClient
from PIL import Image
import pymupdf
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app.core.security import create_access_token
from app.db.session import get_session
from app.main import app
from app.models.entities import (
    AuditLog,
    Client,
    DocumentStatus,
    FinancialYear,
    Invoice,
    LineItem,
    User,
    UserRole,
    ValidationSeverity,
)
from app.services import extractor, gst_validator

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE_DIR = REPO_ROOT / "sample_data"
GROUND_TRUTH = json.loads((SAMPLE_DIR / "ground_truth.json").read_text(encoding="utf-8"))


def _by_error(error_code: str, file_type: str = "pdf") -> dict:
    return next(
        e
        for e in GROUND_TRUTH
        if e["file_type"] == file_type and error_code in e["planted_errors"]
    )


def _clean_entry(file_type: str = "pdf") -> dict:
    return next(
        e
        for e in GROUND_TRUTH
        if e["file_type"] == file_type and not e["planted_errors"]
    )


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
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
        yield session


@pytest.fixture()
def seed_context(db_session: Session) -> dict[str, int]:
    user = User(
        email="ca@example.com",
        full_name="Test CA",
        password_hash="hashed",
        role=UserRole.ADMIN,
    )
    clean_buyer_gstin = _clean_entry("pdf")["buyer_gstin"]
    client_a = Client(
        name="Client A",
        gstin=clean_buyer_gstin,
        state_code=clean_buyer_gstin[:2],
    )
    client_b = Client(
        name="Client B",
        gstin=clean_buyer_gstin,
        state_code=clean_buyer_gstin[:2],
    )
    db_session.add_all([user, client_a, client_b])
    db_session.flush()

    fy_a = FinancialYear(
        client_id=client_a.id,
        label="2026-27",
        start_date=date(2026, 4, 1),
        end_date=date(2027, 3, 31),
    )
    fy_b = FinancialYear(
        client_id=client_b.id,
        label="2026-27",
        start_date=date(2026, 4, 1),
        end_date=date(2027, 3, 31),
    )
    db_session.add_all([fy_a, fy_b])
    db_session.commit()
    return {
        "user_id": user.id,
        "client_a_id": client_a.id,
        "fy_a_id": fy_a.id,
        "client_b_id": client_b.id,
        "fy_b_id": fy_b.id,
    }


@pytest.fixture()
def client(
    db_session: Session,
    seed_context: dict[str, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("SEED_ON_STARTUP", "false")

    def _override_session() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    user = db_session.get(User, seed_context["user_id"])
    token = create_access_token(user)
    options = {"use_uvloop": True} if importlib.util.find_spec("uvloop") else {}
    with TestClient(app, backend_options=options, headers={"Authorization": f"Bearer {token}"}) as tc:
        yield tc
    app.dependency_overrides.clear()


def _make_valid_invoice(**overrides) -> tuple[Invoice, list[LineItem]]:
    sup_gstin = "27AAACA1234B1Z" + gst_validator.compute_gstin_checksum("27AAACA1234B1Z")
    buy_gstin = "27AAECS1122A1Z" + gst_validator.compute_gstin_checksum("27AAECS1122A1Z")
    defaults = dict(
        id=1,
        document_id=1,
        client_id=1,
        financial_year_id=1,
        supplier_name="Apex Supplies",
        supplier_gstin=sup_gstin,
        buyer_gstin=buy_gstin,
        invoice_number="INV/26-27/001",
        invoice_date=date(2026, 5, 1),
        place_of_supply="27-Maharashtra",
        taxable_value=Decimal("1000.00"),
        cgst_amount=Decimal("90.00"),
        sgst_amount=Decimal("90.00"),
        igst_amount=Decimal("0.00"),
        round_off=Decimal("0.00"),
        total_amount=Decimal("1180.00"),
    )
    defaults.update(overrides)
    inv = Invoice(**defaults)
    items = [
        LineItem(
            invoice_id=1,
            description="Widget",
            hsn_sac="4819",
            quantity=Decimal("10.00"),
            unit_price=Decimal("100.00"),
            taxable_amount=Decimal("1000.00"),
            gst_rate=Decimal("18.00"),
            line_total=Decimal("1180.00"),
        )
    ]
    return inv, items


def test_validator_passes_clean_intrastate() -> None:
    inv, items = _make_valid_invoice()
    results = gst_validator.validate_invoice(inv, items)
    assert all(r.passed for r in results), [(r.rule_code, r.message) for r in results if not r.passed]


def test_validator_catches_gstin_format_and_checksum() -> None:
    inv, items = _make_valid_invoice(supplier_gstin="INVALID123")
    by_code = {r.rule_code: r for r in gst_validator.validate_invoice(inv, items)}
    assert not by_code["GSTIN_FORMAT"].passed
    assert not by_code["GSTIN_CHECKSUM"].passed

    good = inv_good = "27AAACA1234B1Z" + gst_validator.compute_gstin_checksum("27AAACA1234B1Z")
    bad_char = "0" if inv_good[-1] != "0" else "1"
    inv2, items2 = _make_valid_invoice(supplier_gstin=good[:14] + bad_char)
    by_code2 = {r.rule_code: r for r in gst_validator.validate_invoice(inv2, items2)}
    assert by_code2["GSTIN_FORMAT"].passed
    assert not by_code2["GSTIN_CHECKSUM"].passed


def test_validator_catches_tax_split_and_pos_mismatch() -> None:
    inv, items = _make_valid_invoice(
        cgst_amount=Decimal("0.00"),
        sgst_amount=Decimal("0.00"),
        igst_amount=Decimal("180.00"),
    )
    by_code = {r.rule_code: r for r in gst_validator.validate_invoice(inv, items)}
    assert not by_code["TAX_SPLIT"].passed

    inv_pos, items_pos = _make_valid_invoice(place_of_supply="29-Karnataka")
    by_code_pos = {r.rule_code: r for r in gst_validator.validate_invoice(inv_pos, items_pos)}
    assert not by_code_pos["POS_MISMATCH"].passed


def test_validator_catches_line_and_grand_total_errors() -> None:
    inv, items = _make_valid_invoice(total_amount=Decimal("1185.00"))
    items[0].line_total = Decimal("1250.00")
    by_code = {r.rule_code: r for r in gst_validator.validate_invoice(inv, items)}
    assert not by_code["LINE_TOTALS"].passed
    assert not by_code["GRAND_TOTAL"].passed

    # An unexplained ₹0.90 variance fails, while an explicit round-off passes.
    inv_tol, items_tol = _make_valid_invoice(total_amount=Decimal("1180.90"))
    by_code_tol = {r.rule_code: r for r in gst_validator.validate_invoice(inv_tol, items_tol)}
    assert not by_code_tol["GRAND_TOTAL"].passed
    inv_round, items_round = _make_valid_invoice(round_off=Decimal("0.90"), total_amount=Decimal("1180.90"))
    by_code_round = {r.rule_code: r for r in gst_validator.validate_invoice(inv_round, items_round)}
    assert by_code_round["GRAND_TOTAL"].passed


def test_extractor_rejects_table_headers_and_buyer_block_as_supplier() -> None:
    sup_gstin = "27AAACO1234B1Z" + gst_validator.compute_gstin_checksum("27AAACO1234B1Z")
    buyer_gstin = "07AAECM3344B1Z" + gst_validator.compute_gstin_checksum("07AAECM3344B1Z")

    for bad_name in (
        "Description",
        "HSN",
        "QTY",
        "Rate",
        "Amount",
        "Taxable",
        "Particulars",
        "SL No",
        "Total",
        "HSN | QTY | RATE | AMOUNT",
        "Particulars | HSN | Qty | Price | Value | GST | Total",
    ):
        text = (
            "Invoice No: INV-HDR-1\n"
            "Invoice Date: 2026-05-01\n"
            f"Supplier Name: {bad_name}\n"
            f"GSTIN: {sup_gstin}\n"
        )
        extracted = extractor.parse_invoice_text(text, "pdf_text")
        assert extracted.supplier_name is None

    # Swapped two-column PDF order puts buyer name/GSTIN before the supplier block.
    stacked = "\n".join(
        [
            "Tax Invoice No: INV-SWAP-1",
            "Bill Date: 2026-05-01",
            "INVOICE TO (BUYER)",
            "Metro Healthcare Clinics LLP",
            f"GSTIN: {buyer_gstin}",
            "SOLD BY (SUPPLIER)",
            "Orion Packaging LLP",
            f"GSTIN: {sup_gstin}",
        ]
    )
    extracted = extractor.parse_invoice_text(stacked, "pdf_text")
    assert extracted.supplier_name is None
    assert extracted.supplier_gstin == sup_gstin
    assert extracted.buyer_gstin == buyer_gstin

    buyer_labeled = "\n".join(
        [
            "Invoice To: Metro Healthcare Clinics LLP",
            f"GSTIN: {buyer_gstin}",
            "Sold By: Metro Healthcare Clinics LLP",
            f"GSTIN: {sup_gstin}",
        ]
    )
    assert extractor.parse_invoice_text(buyer_labeled, "pdf_text").supplier_name is None
    buyer_gstin_as_name = (
        f"Invoice To: Metro Healthcare Clinics LLP\nGSTIN: {buyer_gstin}\n"
        f"Sold By: {buyer_gstin}\nGSTIN: {sup_gstin}\n"
    )
    assert extractor.parse_invoice_text(buyer_gstin_as_name, "pdf_text").supplier_name is None


def test_validator_rejects_table_header_or_buyer_name_as_supplier_name() -> None:
    base_inv, items = _make_valid_invoice()
    client = Client(
        id=1,
        name="Metro Healthcare Clinics LLP",
        gstin=base_inv.buyer_gstin,
        state_code="27",
    )

    for bad_name in (
        "Description",
        "HSN QTY RATE AMOUNT",
        "Particulars | HSN | Qty | Rate | Value",
        "SL NO TOTAL",
        base_inv.buyer_gstin,
        client.name,
    ):
        inv, inv_items = _make_valid_invoice(supplier_name=bad_name)
        rule = next(
            r
            for r in gst_validator.validate_invoice(inv, inv_items, client=client)
            if r.rule_code == "SUPPLIER_NAME_REQUIRED"
        )
        assert not rule.passed
        assert rule.severity == ValidationSeverity.ERROR
        assert rule.field_name == "supplier_name"

    good_inv, good_items = _make_valid_invoice(supplier_name="Apex Supplies")
    good_rule = next(
        r
        for r in gst_validator.validate_invoice(good_inv, good_items, client=client)
        if r.rule_code == "SUPPLIER_NAME_REQUIRED"
    )
    assert good_rule.passed


def test_extractor_pdf_matches_ground_truth() -> None:
    entry = _clean_entry("pdf")
    extracted = extractor.extract(SAMPLE_DIR / entry["relative_path"])
    assert extracted.extraction_method == "pdf_text"
    assert extracted.supplier_gstin == entry["supplier_gstin"]
    assert extracted.buyer_gstin == entry["buyer_gstin"]
    assert extracted.invoice_number == entry["invoice_number"]
    assert str(extracted.invoice_date) == entry["invoice_date"]
    assert extracted.place_of_supply == entry["place_of_supply"]
    assert extracted.taxable_value == Decimal(entry["taxable_value"])
    assert extracted.cgst_amount == Decimal(entry["cgst_amount"])
    assert extracted.sgst_amount == Decimal(entry["sgst_amount"])
    assert extracted.igst_amount == Decimal(entry["igst_amount"])
    assert extracted.round_off == Decimal(entry["round_off"])
    assert extracted.total_amount == Decimal(entry["total_amount"])
    assert len(extracted.line_items) == len(entry["line_items"])


def test_extractor_image_ocr_and_scanned_pdf_fallback(tmp_path: Path) -> None:
    entry = _clean_entry("image")
    img_path = SAMPLE_DIR / entry["relative_path"]
    extracted = extractor.extract(img_path)
    assert extracted.extraction_method == "tesseract_ocr"
    assert extracted.invoice_number == entry["invoice_number"]
    assert extracted.supplier_gstin == entry["supplier_gstin"]
    assert extracted.total_amount == Decimal(entry["total_amount"])

    # Create a scanned (image-only) PDF to confirm OCR fallback path
    scanned_pdf = tmp_path / "scanned.pdf"
    with Image.open(img_path) as im:
        im.convert("RGB").save(scanned_pdf, "PDF", resolution=150.0)
    with pymupdf.open(scanned_pdf) as doc:
        assert not doc[0].get_text("text").strip()

    scanned_extracted = extractor.extract(scanned_pdf)
    assert scanned_extracted.extraction_method == "tesseract_ocr"
    assert scanned_extracted.invoice_number == entry["invoice_number"]


def test_ollama_fallback_when_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("OLLAMA_MODEL", "nonexistent-model")
    entry = _clean_entry("pdf")
    extracted = extractor.extract(SAMPLE_DIR / entry["relative_path"])
    assert extracted.llm_provider is None
    assert extracted.invoice_number == entry["invoice_number"]


def test_health_and_upload_lifecycle_with_client_isolation(
    client: TestClient, db_session: Session, seed_context: dict[str, int]
) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    entry = _clean_entry("pdf")
    pdf_bytes = (SAMPLE_DIR / entry["relative_path"]).read_bytes()

    # 1st upload under Client A -> extracted cleanly
    resp1 = client.post(
        "/api/documents/upload",
        data={
            "client_id": str(seed_context["client_a_id"]),
            "financial_year_id": str(seed_context["fy_a_id"]),
            "uploaded_by": str(seed_context["user_id"]),
        },
        files={"file": ("invoice_clean.pdf", pdf_bytes, "application/pdf")},
    )
    assert resp1.status_code == 201, resp1.text
    body1 = resp1.json()
    assert body1["document"]["status"] == DocumentStatus.EXTRACTED.value
    assert body1["document"]["extraction_method"] == "pdf_text"
    assert body1["invoice"]["is_duplicate"] is False
    assert all(
        r["passed"] for r in body1["validation_results"] if r["severity"] == ValidationSeverity.ERROR.value
    )

    # 2nd upload of same invoice under Client A -> flagged as DUPLICATE_INVOICE
    resp2 = client.post(
        "/api/documents/upload",
        data={
            "client_id": str(seed_context["client_a_id"]),
            "financial_year_id": str(seed_context["fy_a_id"]),
            "uploaded_by": str(seed_context["user_id"]),
        },
        files={"file": ("invoice_dup.pdf", pdf_bytes, "application/pdf")},
    )
    assert resp2.status_code == 201
    body2 = resp2.json()
    assert body2["document"]["status"] == DocumentStatus.NEEDS_REVIEW.value
    assert body2["invoice"]["is_duplicate"] is True
    dup_rules = [r for r in body2["validation_results"] if r["rule_code"] == "DUPLICATE_INVOICE"]
    assert len(dup_rules) == 1 and not dup_rules[0]["passed"]

    # Same invoice under Client B -> NOT flagged as duplicate (client isolation)
    resp3 = client.post(
        "/api/documents/upload",
        data={
            "client_id": str(seed_context["client_b_id"]),
            "financial_year_id": str(seed_context["fy_b_id"]),
            "uploaded_by": str(seed_context["user_id"]),
        },
        files={"file": ("invoice_client_b.pdf", pdf_bytes, "application/pdf")},
    )
    assert resp3.status_code == 201
    body3 = resp3.json()
    assert body3["invoice"]["is_duplicate"] is False
    assert body3["document"]["status"] == DocumentStatus.EXTRACTED.value

    # Audit logs recorded for all 3 processed documents
    logs = db_session.exec(select(AuditLog)).all()
    assert len(logs) == 3

    # Unsupported extension rejected
    bad_ext = client.post(
        "/api/documents/upload",
        data={
            "client_id": str(seed_context["client_a_id"]),
            "financial_year_id": str(seed_context["fy_a_id"]),
        },
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad_ext.status_code == 400


@pytest.mark.parametrize(
    "planted_error,expected_rule",
    [
        ("GSTIN_CHECKSUM", "GSTIN_CHECKSUM"),
        ("TAX_SPLIT", "TAX_SPLIT"),
        ("WRONG_TOTAL", "GRAND_TOTAL"),
        ("POS_MISMATCH", "POS_MISMATCH"),
    ],
)
def test_upload_detects_planted_errors(
    client: TestClient,
    seed_context: dict[str, int],
    planted_error: str,
    expected_rule: str,
) -> None:
    entry = _by_error(planted_error, "pdf")
    pdf_bytes = (SAMPLE_DIR / entry["relative_path"]).read_bytes()
    resp = client.post(
        "/api/documents/upload",
        data={
            "client_id": str(seed_context["client_a_id"]),
            "financial_year_id": str(seed_context["fy_a_id"]),
            "uploaded_by": str(seed_context["user_id"]),
        },
        files={"file": (Path(entry["relative_path"]).name, pdf_bytes, "application/pdf")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["document"]["status"] == DocumentStatus.NEEDS_REVIEW.value
    failed = {r["rule_code"] for r in body["validation_results"] if not r["passed"]}
    assert expected_rule in failed, f"Expected {expected_rule} in {failed}"
