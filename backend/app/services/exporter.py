from collections import defaultdict
import csv
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import io
import logging
import re
import xml.etree.ElementTree as ET

from sqlmodel import Session, select

from app.models.entities import Client, Document, DocumentStatus, Invoice, LineItem, ValidationSeverity
from app.schemas.api import ExcludedInvoiceItem, MonthlyRegisterResponse, MonthlyRegisterRow

logger = logging.getLogger(__name__)
ZERO = Decimal("0.00")
MAX_TALLY_ROUND_OFF = Decimal("1.00")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value: object) -> str:
    """Escape spreadsheet formula-injection prefixes on string CSV cells."""
    text = "" if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text

# Standard Tally ledger names created/referenced in exported purchase vouchers
TALLY_CORE_LEDGERS: list[tuple[str, str]] = [
    ("GST Purchases", "Purchase Accounts"),
    ("Input CGST", "Duties & Taxes"),
    ("Input SGST", "Duties & Taxes"),
    ("Input IGST", "Duties & Taxes"),
    ("Round Off", "Indirect Expenses"),
]


def _q2(value: Decimal) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class ExportBatch:
    approved_count: int
    exported: list[Invoice]
    excluded: list[ExcludedInvoiceItem]


def evaluate_export_batch(
    session: Session,
    client_id: int,
    financial_year_id: int,
    for_tally: bool = False,
) -> ExportBatch:
    """Partition all APPROVED invoices into exported vs excluded with exact reasons."""
    from app.services.gst_validator import validate_invoice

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
    approved = list(session.exec(stmt).all())
    exported: list[Invoice] = []
    excluded: list[ExcludedInvoiceItem] = []

    for invoice in approved:
        reasons: list[str] = []
        if invoice.is_duplicate:
            reasons.append("DUPLICATE_INVOICE")

        items = session.exec(
            select(LineItem)
            .where(LineItem.invoice_id == invoice.id)
            .order_by(LineItem.id)
        ).all()
        results = validate_invoice(invoice, items, session=session)
        for res in results:
            if not res.passed and res.severity == ValidationSeverity.ERROR:
                if res.rule_code not in reasons:
                    reasons.append(res.rule_code)

        if for_tally:
            taxable = _q2(invoice.taxable_value)
            cgst = _q2(invoice.cgst_amount)
            sgst = _q2(invoice.sgst_amount)
            igst = _q2(invoice.igst_amount)
            total = _q2(invoice.total_amount)
            diff = _q2(total - (taxable + cgst + sgst + igst))
            if abs(diff) > MAX_TALLY_ROUND_OFF:
                reasons.append(f"UNBALANCED_TALLY_VOUCHER (diff={diff})")

        if reasons:
            logger.warning(
                "Excluding approved invoice %s from export: %s",
                invoice.id,
                ", ".join(reasons),
            )
            excluded.append(
                ExcludedInvoiceItem(
                    invoice_id=invoice.id,  # type: ignore[arg-type]
                    document_id=invoice.document_id,
                    invoice_number=invoice.invoice_number,
                    supplier_name=invoice.supplier_name,
                    total_amount=_q2(invoice.total_amount),
                    reasons=reasons,
                )
            )
        else:
            exported.append(invoice)

    return ExportBatch(
        approved_count=len(approved),
        exported=exported,
        excluded=excluded,
    )


def get_approved_invoices(
    session: Session, client_id: int, financial_year_id: int
) -> list[Invoice]:
    return evaluate_export_batch(session, client_id, financial_year_id).exported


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
                _sanitize_csv_cell(inv.invoice_number or ""),
                _sanitize_csv_cell(inv.invoice_date.isoformat() if inv.invoice_date else ""),
                _sanitize_csv_cell(inv.supplier_name or ""),
                _sanitize_csv_cell(inv.supplier_gstin or ""),
                _sanitize_csv_cell(inv.buyer_gstin or ""),
                _sanitize_csv_cell(inv.place_of_supply or ""),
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


def _add_ledger_master_stub(
    parent: ET.Element, name: str, group_parent: str
) -> None:
    tally_msg = ET.SubElement(parent, "TALLYMESSAGE")
    tally_msg.set("xmlns:UDF", "TallyUDF")
    ledger = ET.SubElement(tally_msg, "LEDGER")
    ledger.set("NAME", name)
    ledger.set("ACTION", "Create")
    ET.SubElement(ledger, "NAME").text = name
    ET.SubElement(ledger, "PARENT").text = group_parent


def build_tally_xml(invoices: list[Invoice], client: Client) -> bytes:
    """Build valid Tally-compatible Purchase Voucher import XML with balanced entries."""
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

    eligible: list[tuple[Invoice, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]] = []
    party_names: list[str] = []
    seen_parties: set[str] = set()

    for inv in invoices:
        if inv.is_duplicate:
            logger.warning("Skipping duplicate invoice %s from Tally XML export.", inv.id)
            continue

        taxable = _q2(inv.taxable_value)
        cgst = _q2(inv.cgst_amount)
        sgst = _q2(inv.sgst_amount)
        igst = _q2(inv.igst_amount)
        total = _q2(inv.total_amount)
        # Reconcile exact debit/credit balance via Round Off; skip grossly unbalanced vouchers
        balance_round_off = _q2(total - (taxable + cgst + sgst + igst))
        if abs(balance_round_off) > MAX_TALLY_ROUND_OFF:
            logger.warning(
                "Skipping unbalanced invoice %s from Tally XML export (diff=%s).",
                inv.id,
                balance_round_off,
            )
            continue

        party_name = inv.supplier_name or "Sundry Creditor"
        if party_name not in seen_parties:
            seen_parties.add(party_name)
            party_names.append(party_name)

        eligible.append((inv, taxable, cgst, sgst, igst, balance_round_off, total))

    # Emit ledger master stubs so Tally can resolve/create required ledgers cleanly
    for ledger_name, parent_group in TALLY_CORE_LEDGERS:
        _add_ledger_master_stub(request_data, ledger_name, parent_group)
    for party_name in party_names:
        _add_ledger_master_stub(request_data, party_name, "Sundry Creditors")

    for inv, taxable, cgst, sgst, igst, round_off, total in eligible:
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

        # In Tally XML, debits are negative ("Yes") and credits are positive ("No")
        entries: list[tuple[str, str, Decimal]] = [
            (party_name, "No", total),
            ("GST Purchases", "Yes", -taxable),
        ]
        if cgst != ZERO:
            entries.append(("Input CGST", "Yes", -cgst))
        if sgst != ZERO:
            entries.append(("Input SGST", "Yes", -sgst))
        if igst != ZERO:
            entries.append(("Input IGST", "Yes", -igst))
        if round_off != ZERO:
            is_debit = "Yes" if round_off > ZERO else "No"
            entries.append(("Round Off", is_debit, -round_off))

        net = _q2(sum((amt for _, _, amt in entries), ZERO))
        if net != ZERO:
            logger.warning("Skipping voucher %s due to non-zero net %s.", inv.id, net)
            request_data.remove(tally_msg)
            continue

        for ledger_name, is_deemed_positive, amount in entries:
            _add_ledger_entry(voucher, ledger_name, is_deemed_positive, amount)

    ET.indent(envelope, space="  ")
    return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)


def validate_tally_xml(xml_bytes: bytes) -> list[str]:
    """Validate Tally XML hierarchy, voucher dates, ledger names, and exact 0.00 balance."""
    errors: list[str] = []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        return [f"Malformed XML: {exc}"]

    if root.tag != "ENVELOPE":
        errors.append(f"Root tag must be 'ENVELOPE', got '{root.tag}'.")
        return errors

    header = root.find("HEADER")
    if header is None or not (header.findtext("TALLYREQUEST") or "").strip():
        errors.append("Missing required HEADER/TALLYREQUEST element.")

    body = root.find("BODY")
    import_data = body.find("IMPORTDATA") if body is not None else None
    request_data = import_data.find("REQUESTDATA") if import_data is not None else None
    if request_data is None:
        errors.append("Missing required BODY/IMPORTDATA/REQUESTDATA element.")
        return errors

    for idx, ledger in enumerate(request_data.findall("./TALLYMESSAGE/LEDGER"), start=1):
        if not (ledger.findtext("NAME") or "").strip():
            errors.append(f"LEDGER #{idx} has empty NAME.")
        if not (ledger.findtext("PARENT") or "").strip():
            errors.append(f"LEDGER #{idx} has empty PARENT.")

    for idx, voucher in enumerate(request_data.findall("./TALLYMESSAGE/VOUCHER"), start=1):
        vch_date = (voucher.findtext("DATE") or "").strip()
        if not re.fullmatch(r"\d{8}", vch_date):
            errors.append(f"VOUCHER #{idx} DATE '{vch_date}' must match YYYYMMDD.")
        else:
            try:
                datetime.strptime(vch_date, "%Y%m%d")
            except ValueError:
                errors.append(f"VOUCHER #{idx} DATE '{vch_date}' is not a valid calendar date.")

        if not (voucher.findtext("PARTYLEDGERNAME") or "").strip():
            errors.append(f"VOUCHER #{idx} has empty PARTYLEDGERNAME.")
        if not (voucher.findtext("VOUCHERNUMBER") or "").strip():
            errors.append(f"VOUCHER #{idx} has empty VOUCHERNUMBER.")

        entries = voucher.findall("ALLLEDGERENTRIES.LIST")
        if len(entries) < 2:
            errors.append(f"VOUCHER #{idx} must contain at least 2 ledger entries.")
            continue

        net = ZERO
        for e_idx, entry in enumerate(entries, start=1):
            ledger_name = (entry.findtext("LEDGERNAME") or "").strip()
            if not ledger_name:
                errors.append(f"VOUCHER #{idx} entry #{e_idx} has empty LEDGERNAME.")
            deemed = (entry.findtext("ISDEEMEDPOSITIVE") or "").strip()
            if deemed not in {"Yes", "No"}:
                errors.append(f"VOUCHER #{idx} entry #{e_idx} ISDEEMEDPOSITIVE must be Yes/No.")
            raw_amt = (entry.findtext("AMOUNT") or "").strip()
            try:
                net = _q2(net + Decimal(raw_amt))
            except InvalidOperation:
                errors.append(f"VOUCHER #{idx} entry #{e_idx} has invalid AMOUNT '{raw_amt}'.")

        if net != ZERO:
            errors.append(f"VOUCHER #{idx} ledger entries do not balance (net={net:.2f}).")

    return errors


def build_monthly_register(
    invoices: list[Invoice],
    client_id: int,
    financial_year_id: int,
    approved_count: int | None = None,
    excluded: list[ExcludedInvoiceItem] | None = None,
) -> MonthlyRegisterResponse:
    excluded_list = list(excluded) if excluded is not None else []
    total_approved = (
        approved_count if approved_count is not None else len(invoices) + len(excluded_list)
    )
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
        approved_count=total_approved,
        exported_count=len(invoices),
        excluded_count=len(excluded_list),
        excluded_invoices=excluded_list,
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
                _sanitize_csv_cell(row.month),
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
