from collections import defaultdict
import csv
from decimal import Decimal, ROUND_HALF_UP
import io
import xml.etree.ElementTree as ET

from sqlmodel import Session, select

from app.models.entities import Client, Document, DocumentStatus, Invoice
from app.schemas.api import MonthlyRegisterResponse, MonthlyRegisterRow

ZERO = Decimal("0.00")


def _q2(value: Decimal) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def get_approved_invoices(
    session: Session, client_id: int, financial_year_id: int
) -> list[Invoice]:
    stmt = (
        select(Invoice)
        .join(Document, Invoice.document_id == Document.id)  # type: ignore[arg-type]
        .where(
            Invoice.client_id == client_id,
            Invoice.financial_year_id == financial_year_id,
            Document.status == DocumentStatus.APPROVED,
        )
        .order_by(Invoice.invoice_date, Invoice.id)
    )
    return list(session.exec(stmt).all())


def build_csv(invoices: list[Invoice]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "invoice_number",
            "invoice_date",
            "supplier_name",
            "supplier_gstin",
            "buyer_gstin",
            "place_of_supply",
            "taxable_value",
            "cgst_amount",
            "sgst_amount",
            "igst_amount",
            "round_off",
            "total_amount",
        ]
    )
    for inv in invoices:
        writer.writerow(
            [
                inv.invoice_number or "",
                inv.invoice_date.isoformat() if inv.invoice_date else "",
                inv.supplier_name or "",
                inv.supplier_gstin or "",
                inv.buyer_gstin or "",
                inv.place_of_supply or "",
                f"{_q2(inv.taxable_value):.2f}",
                f"{_q2(inv.cgst_amount):.2f}",
                f"{_q2(inv.sgst_amount):.2f}",
                f"{_q2(inv.igst_amount):.2f}",
                f"{_q2(inv.round_off):.2f}",
                f"{_q2(inv.total_amount):.2f}",
            ]
        )
    return buf.getvalue()


def _add_ledger_entry(
    parent: ET.Element, ledger_name: str, is_deemed_positive: str, amount: Decimal
) -> None:
    entry = ET.SubElement(parent, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(entry, "LEDGERNAME").text = ledger_name
    ET.SubElement(entry, "ISDEEMEDPOSITIVE").text = is_deemed_positive
    ET.SubElement(entry, "AMOUNT").text = f"{_q2(amount):.2f}"


def build_tally_xml(invoices: list[Invoice], client: Client) -> bytes:
    """Build valid Tally-compatible Purchase Voucher import XML."""
    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "TALLYREQUEST").text = "Import Data"

    body = ET.SubElement(envelope, "BODY")
    import_data = ET.SubElement(body, "IMPORTDATA")

    request_desc = ET.SubElement(import_data, "REQUESTDESC")
    ET.SubElement(request_desc, "REPORTNAME").text = "Vouchers"
    static_vars = ET.SubElement(request_desc, "STATICVARIABLES")
    ET.SubElement(static_vars, "SVCURRENTCOMPANY").text = client.name

    request_data = ET.SubElement(import_data, "REQUESTDATA")

    for inv in invoices:
        tally_msg = ET.SubElement(request_data, "TALLYMESSAGE")
        tally_msg.set("xmlns:UDF", "TallyUDF")

        voucher = ET.SubElement(tally_msg, "VOUCHER")
        voucher.set("VCHTYPE", "Purchase")
        voucher.set("ACTION", "Create")

        vch_date = inv.invoice_date.strftime("%Y%m%d") if inv.invoice_date else ""
        party_name = inv.supplier_name or "Sundry Creditor"

        ET.SubElement(voucher, "DATE").text = vch_date
        ET.SubElement(voucher, "VOUCHERTYPENAME").text = "Purchase"
        ET.SubElement(voucher, "VOUCHERNUMBER").text = inv.invoice_number or f"INV-{inv.id}"
        ET.SubElement(voucher, "REFERENCE").text = inv.invoice_number or ""
        ET.SubElement(voucher, "PARTYLEDGERNAME").text = party_name
        ET.SubElement(voucher, "PARTYGSTIN").text = inv.supplier_gstin or ""
        ET.SubElement(voucher, "PLACEOFSUPPLY").text = inv.place_of_supply or ""

        taxable = _q2(inv.taxable_value)
        cgst = _q2(inv.cgst_amount)
        sgst = _q2(inv.sgst_amount)
        igst = _q2(inv.igst_amount)
        round_off = _q2(inv.round_off)
        total = _q2(inv.total_amount)

        # In Tally XML, debits are negative ("Yes") and credits are positive ("No")
        _add_ledger_entry(voucher, party_name, "No", total)
        _add_ledger_entry(voucher, "GST Purchases", "Yes", -taxable)
        if cgst != ZERO:
            _add_ledger_entry(voucher, "Input CGST", "Yes", -cgst)
        if sgst != ZERO:
            _add_ledger_entry(voucher, "Input SGST", "Yes", -sgst)
        if igst != ZERO:
            _add_ledger_entry(voucher, "Input IGST", "Yes", -igst)
        if round_off != ZERO:
            is_debit = "Yes" if round_off > ZERO else "No"
            _add_ledger_entry(voucher, "Round Off", is_debit, -round_off)

    ET.indent(envelope, space="  ")
    return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)


def build_monthly_register(
    invoices: list[Invoice], client_id: int, financial_year_id: int
) -> MonthlyRegisterResponse:
    buckets: dict[str, list[Invoice]] = defaultdict(list)
    for inv in invoices:
        key = inv.invoice_date.strftime("%Y-%m") if inv.invoice_date else "unknown"
        buckets[key].append(inv)

    rows: list[MonthlyRegisterRow] = []
    grand_taxable = ZERO
    grand_cgst = ZERO
    grand_sgst = ZERO
    grand_igst = ZERO
    grand_round = ZERO
    grand_total = ZERO

    for month_key in sorted(buckets.keys()):
        group = buckets[month_key]
        taxable = _q2(sum((Decimal(i.taxable_value) for i in group), ZERO))
        cgst = _q2(sum((Decimal(i.cgst_amount) for i in group), ZERO))
        sgst = _q2(sum((Decimal(i.sgst_amount) for i in group), ZERO))
        igst = _q2(sum((Decimal(i.igst_amount) for i in group), ZERO))
        round_off = _q2(sum((Decimal(i.round_off) for i in group), ZERO))
        total = _q2(sum((Decimal(i.total_amount) for i in group), ZERO))

        grand_taxable = _q2(grand_taxable + taxable)
        grand_cgst = _q2(grand_cgst + cgst)
        grand_sgst = _q2(grand_sgst + sgst)
        grand_igst = _q2(grand_igst + igst)
        grand_round = _q2(grand_round + round_off)
        grand_total = _q2(grand_total + total)

        rows.append(
            MonthlyRegisterRow(
                month=month_key,
                invoice_count=len(group),
                taxable_value=taxable,
                cgst_amount=cgst,
                sgst_amount=sgst,
                igst_amount=igst,
                round_off=round_off,
                total_amount=total,
            )
        )

    grand_row = MonthlyRegisterRow(
        month="TOTAL",
        invoice_count=len(invoices),
        taxable_value=grand_taxable,
        cgst_amount=grand_cgst,
        sgst_amount=grand_sgst,
        igst_amount=grand_igst,
        round_off=grand_round,
        total_amount=grand_total,
    )
    return MonthlyRegisterResponse(
        client_id=client_id,
        financial_year_id=financial_year_id,
        months=rows,
        grand_total=grand_row,
    )


def build_monthly_register_csv(register: MonthlyRegisterResponse) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "month",
            "invoice_count",
            "taxable_value",
            "cgst_amount",
            "sgst_amount",
            "igst_amount",
            "round_off",
            "total_amount",
        ]
    )
    for row in [*register.months, register.grand_total]:
        writer.writerow(
            [
                row.month,
                row.invoice_count,
                f"{_q2(row.taxable_value):.2f}",
                f"{_q2(row.cgst_amount):.2f}",
                f"{_q2(row.sgst_amount):.2f}",
                f"{_q2(row.igst_amount):.2f}",
                f"{_q2(row.round_off):.2f}",
                f"{_q2(row.total_amount):.2f}",
            ]
        )
    return buf.getvalue()
