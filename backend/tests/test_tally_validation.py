from datetime import date
from decimal import Decimal

from app.models.entities import Client, Invoice
from app.services.exporter import build_tally_xml, validate_tally_xml


def _sample_invoice() -> tuple[Client, Invoice]:
    client = Client(id=1, name="Metro Healthcare", gstin="07AAECM3344B1ZX", state_code="07")
    inv = Invoice(
        id=1,
        document_id=1,
        client_id=1,
        financial_year_id=1,
        supplier_name="Apex Supplies Pvt Ltd",
        supplier_gstin="27AAACA1234B1ZY",
        buyer_gstin="07AAECM3344B1ZX",
        invoice_number="INV/26-27/001",
        invoice_date=date(2026, 7, 15),
        place_of_supply="07-Delhi",
        taxable_value=Decimal("1000.00"),
        cgst_amount=Decimal("0.00"),
        sgst_amount=Decimal("0.00"),
        igst_amount=Decimal("180.00"),
        round_off=Decimal("0.00"),
        total_amount=Decimal("1180.40"),
    )
    return client, inv


def test_generated_tally_xml_passes_structural_validator() -> None:
    client, inv = _sample_invoice()
    xml_bytes = build_tally_xml([inv], client)
    assert validate_tally_xml(xml_bytes) == []


def test_validator_rejects_malformed_and_missing_structure() -> None:
    assert validate_tally_xml(b"<ENVELOPE><broken") != []
    assert validate_tally_xml(b"<WRONG/>") != []
    assert validate_tally_xml(b"<ENVELOPE><BODY/></ENVELOPE>") != []


def test_validator_rejects_unbalanced_bad_date_and_empty_names() -> None:
    bad_xml = b"""<?xml version="1.0" encoding="utf-8"?>
    <ENVELOPE>
      <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
      <BODY>
        <IMPORTDATA>
          <REQUESTDATA>
            <TALLYMESSAGE>
              <VOUCHER VCHTYPE="Purchase" ACTION="Create">
                <DATE>20261399</DATE>
                <VOUCHERNUMBER>INV-1</VOUCHERNUMBER>
                <PARTYLEDGERNAME></PARTYLEDGERNAME>
                <ALLLEDGERENTRIES.LIST>
                  <LEDGERNAME></LEDGERNAME>
                  <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                  <AMOUNT>100.00</AMOUNT>
                </ALLLEDGERENTRIES.LIST>
                <ALLLEDGERENTRIES.LIST>
                  <LEDGERNAME>GST Purchases</LEDGERNAME>
                  <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                  <AMOUNT>-90.00</AMOUNT>
                </ALLLEDGERENTRIES.LIST>
              </VOUCHER>
            </TALLYMESSAGE>
          </REQUESTDATA>
        </IMPORTDATA>
      </BODY>
    </ENVELOPE>
    """
    errors = validate_tally_xml(bad_xml)
    joined = " | ".join(errors)
    assert "calendar date" in joined
    assert "PARTYLEDGERNAME" in joined
    assert "LEDGERNAME" in joined
    assert "do not balance" in joined
