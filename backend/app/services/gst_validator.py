from collections.abc import Sequence
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Optional

from sqlalchemy import func
from sqlmodel import Session, select

from app.models.entities import (
    Client,
    Document,
    DocumentStatus,
    FinancialYear,
    Invoice,
    LineItem,
    ValidationResult,
    ValidationSeverity,
)

GSTIN_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_FORMAT_RE = re.compile(
    r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"
)
STATE_CODE_RE = re.compile(r"^\s*(\d{2})")
VALID_STATE_CODES = {f"{n:02d}" for n in range(1, 39)} | {"97", "99"}

TAX_SPLIT_TOLERANCE = Decimal("0.02")
LINE_TOTAL_TOLERANCE = Decimal("0.05")
GRAND_TOTAL_TOLERANCE = Decimal("0.05")


def _q2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def compute_gstin_checksum(gstin14: str) -> str:
    """Compute Indian GSTIN Mod-36 check character (matches generate_samples.py)."""
    if len(gstin14) != 14:
        raise ValueError(f"Expected 14-char GSTIN prefix, got {gstin14!r}")
    total = 0
    for idx, ch in enumerate(gstin14.upper()):
        factor = 2 if idx % 2 == 1 else 1
        code_point = GSTIN_CHARSET.index(ch)
        product = code_point * factor
        total += (product // 36) + (product % 36)
    check_point = (36 - (total % 36)) % 36
    return GSTIN_CHARSET[check_point]


def extract_state_code(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    match = STATE_CODE_RE.match(value.strip())
    return match.group(1) if match else None


def _result(
    invoice_id: Optional[int],
    rule_code: str,
    severity: ValidationSeverity,
    passed: bool,
    message: str,
    field_name: Optional[str] = None,
) -> ValidationResult:
    return ValidationResult(
        invoice_id=invoice_id or 0,
        rule_code=rule_code,
        severity=severity,
        passed=passed,
        message=message,
        field_name=field_name,
    )


def _check_gstin_format(invoice: Invoice) -> list[ValidationResult]:
    results: list[ValidationResult] = []
    sup = (invoice.supplier_gstin or "").strip().upper()
    if not sup:
        results.append(
            _result(
                invoice.id,
                "GSTIN_FORMAT",
                ValidationSeverity.ERROR,
                False,
                "Supplier GSTIN is missing.",
                "supplier_gstin",
            )
        )
    elif GSTIN_FORMAT_RE.match(sup):
        results.append(
            _result(
                invoice.id,
                "GSTIN_FORMAT",
                ValidationSeverity.ERROR,
                True,
                f"Supplier GSTIN '{sup}' matches the 15-character GSTIN format.",
                "supplier_gstin",
            )
        )
    else:
        results.append(
            _result(
                invoice.id,
                "GSTIN_FORMAT",
                ValidationSeverity.ERROR,
                False,
                f"Supplier GSTIN '{sup}' does not match the 15-character GSTIN format.",
                "supplier_gstin",
            )
        )

    buyer = (invoice.buyer_gstin or "").strip().upper()
    if buyer and not GSTIN_FORMAT_RE.match(buyer):
        results.append(
            _result(
                invoice.id,
                "GSTIN_FORMAT",
                ValidationSeverity.ERROR,
                False,
                f"Buyer GSTIN '{buyer}' does not match the 15-character GSTIN format.",
                "buyer_gstin",
            )
        )
    return results


def _check_gstin_checksum(invoice: Invoice) -> ValidationResult:
    sup = (invoice.supplier_gstin or "").strip().upper()
    if len(sup) != 15 or any(ch not in GSTIN_CHARSET for ch in sup):
        return _result(
            invoice.id,
            "GSTIN_CHECKSUM",
            ValidationSeverity.ERROR,
            False,
            f"Cannot verify Mod-36 checksum for invalid supplier GSTIN '{sup}'.",
            "supplier_gstin",
        )
    expected = compute_gstin_checksum(sup[:14])
    actual = sup[14]
    if actual == expected:
        return _result(
            invoice.id,
            "GSTIN_CHECKSUM",
            ValidationSeverity.ERROR,
            True,
            f"Supplier GSTIN '{sup}' passed Mod-36 checksum validation.",
            "supplier_gstin",
        )
    return _result(
        invoice.id,
        "GSTIN_CHECKSUM",
        ValidationSeverity.ERROR,
        False,
        f"Supplier GSTIN '{sup}' failed Mod-36 checksum (expected '{expected}', found '{actual}').",
        "supplier_gstin",
    )


def _check_pos_mismatch(invoice: Invoice) -> ValidationResult:
    sup_state = extract_state_code(invoice.supplier_gstin)
    buyer_state = extract_state_code(invoice.buyer_gstin)
    pos_code = extract_state_code(invoice.place_of_supply)

    if not pos_code or pos_code not in VALID_STATE_CODES:
        return _result(
            invoice.id,
            "POS_MISMATCH",
            ValidationSeverity.ERROR,
            False,
            f"Place of Supply '{invoice.place_of_supply}' is missing or has an invalid state code.",
            "place_of_supply",
        )

    if not sup_state or sup_state not in VALID_STATE_CODES:
        return _result(
            invoice.id,
            "POS_MISMATCH",
            ValidationSeverity.ERROR,
            False,
            f"Supplier state code '{sup_state}' from GSTIN is missing or invalid.",
            "supplier_gstin",
        )

    if buyer_state and buyer_state != pos_code:
        return _result(
            invoice.id,
            "POS_MISMATCH",
            ValidationSeverity.WARNING,
            False,
            f"Place of Supply state code '{pos_code}' differs from buyer GSTIN state code '{buyer_state}' (valid for bill-to/ship-to; override reason required to approve).",
            "place_of_supply",
        )

    return _result(
        invoice.id,
        "POS_MISMATCH",
        ValidationSeverity.WARNING,
        True,
        f"Place of Supply state code '{pos_code}' is consistent with GSTIN state codes.",
        "place_of_supply",
    )


def _check_tax_split(invoice: Invoice) -> ValidationResult:
    sup_state = extract_state_code(invoice.supplier_gstin)
    pos_code = extract_state_code(invoice.place_of_supply)
    cgst = _q2(Decimal(invoice.cgst_amount))
    sgst = _q2(Decimal(invoice.sgst_amount))
    igst = _q2(Decimal(invoice.igst_amount))
    taxable = _q2(Decimal(invoice.taxable_value))

    if not sup_state or not pos_code:
        return _result(
            invoice.id,
            "TAX_SPLIT",
            ValidationSeverity.WARNING,
            False,
            "Cannot verify CGST/SGST vs. IGST split because supplier state or Place of Supply is missing.",
            "place_of_supply",
        )

    is_intrastate = sup_state == pos_code
    has_tax = taxable > Decimal("0.00")

    if is_intrastate:
        if igst > TAX_SPLIT_TOLERANCE:
            return _result(
                invoice.id,
                "TAX_SPLIT",
                ValidationSeverity.ERROR,
                False,
                f"Intra-state invoice (state {sup_state}) charged IGST ({igst}); expected CGST + SGST with IGST = 0.",
                "igst_amount",
            )
        if abs(cgst - sgst) > TAX_SPLIT_TOLERANCE:
            return _result(
                invoice.id,
                "TAX_SPLIT",
                ValidationSeverity.ERROR,
                False,
                f"Intra-state CGST ({cgst}) and SGST ({sgst}) are unequal.",
                "cgst_amount",
            )
        if has_tax and (cgst + sgst) <= Decimal("0.00"):
            return _result(
                invoice.id,
                "TAX_SPLIT",
                ValidationSeverity.ERROR,
                False,
                f"Intra-state invoice with taxable value {taxable} is missing CGST/SGST.",
                "cgst_amount",
            )
        return _result(
            invoice.id,
            "TAX_SPLIT",
            ValidationSeverity.ERROR,
            True,
            f"Intra-state tax split is valid (CGST {cgst}, SGST {sgst}, IGST 0.00).",
            "cgst_amount",
        )

    # Inter-state
    if cgst > TAX_SPLIT_TOLERANCE or sgst > TAX_SPLIT_TOLERANCE:
        return _result(
            invoice.id,
            "TAX_SPLIT",
            ValidationSeverity.ERROR,
            False,
            f"Inter-state invoice ({sup_state} -> {pos_code}) charged CGST ({cgst})/SGST ({sgst}); expected IGST only.",
            "igst_amount",
        )
    if has_tax and igst <= Decimal("0.00"):
        return _result(
            invoice.id,
            "TAX_SPLIT",
            ValidationSeverity.ERROR,
            False,
            f"Inter-state invoice ({sup_state} -> {pos_code}) with taxable value {taxable} is missing IGST.",
            "igst_amount",
        )
    return _result(
        invoice.id,
        "TAX_SPLIT",
        ValidationSeverity.ERROR,
        True,
        f"Inter-state tax split is valid (IGST {igst}, CGST 0.00, SGST 0.00).",
        "igst_amount",
    )


def _check_line_totals(
    invoice: Invoice, line_items: Sequence[LineItem]
) -> ValidationResult:
    if not line_items:
        return _result(
            invoice.id,
            "LINE_TOTALS",
            ValidationSeverity.WARNING,
            False,
            "No line items were extracted to verify line-level arithmetic.",
            "line_items",
        )

    issues: list[str] = []
    for idx, item in enumerate(line_items, start=1):
        qty = Decimal(item.quantity)
        unit_price = Decimal(item.unit_price)
        taxable = _q2(Decimal(item.taxable_amount))
        gst_rate = Decimal(item.gst_rate)
        line_total = _q2(Decimal(item.line_total))

        expected_taxable = _q2(qty * unit_price)
        if abs(expected_taxable - taxable) > LINE_TOTAL_TOLERANCE:
            issues.append(
                f"Line {idx}: qty*rate ({expected_taxable}) != taxable ({taxable})"
            )

        expected_tax = _q2(taxable * gst_rate / Decimal("100"))
        expected_total = _q2(taxable + expected_tax)
        if abs(expected_total - line_total) > LINE_TOTAL_TOLERANCE:
            issues.append(
                f"Line {idx}: taxable+tax ({expected_total}) != line total ({line_total})"
            )

    if issues:
        return _result(
            invoice.id,
            "LINE_TOTALS",
            ValidationSeverity.ERROR,
            False,
            "; ".join(issues) + ".",
            "line_items",
        )

    return _result(
        invoice.id,
        "LINE_TOTALS",
        ValidationSeverity.ERROR,
        True,
        f"All {len(line_items)} line item(s) reconciled cleanly.",
        "line_items",
    )


def _check_grand_total(invoice: Invoice) -> ValidationResult:
    taxable = _q2(Decimal(invoice.taxable_value))
    cgst = _q2(Decimal(invoice.cgst_amount))
    sgst = _q2(Decimal(invoice.sgst_amount))
    igst = _q2(Decimal(invoice.igst_amount))
    round_off = _q2(Decimal(invoice.round_off))
    total = _q2(Decimal(invoice.total_amount))

    expected = _q2(taxable + cgst + sgst + igst + round_off)
    diff = abs(expected - total)
    valid_round_off = abs(round_off) <= Decimal("1.00")
    if diff <= GRAND_TOTAL_TOLERANCE and valid_round_off:
        return _result(
            invoice.id,
            "GRAND_TOTAL",
            ValidationSeverity.ERROR,
            True,
            f"Grand total {total} matches taxable + taxes + round-off ({expected}).",
            "total_amount",
        )
    return _result(
        invoice.id,
        "GRAND_TOTAL",
        ValidationSeverity.ERROR,
        False,
        f"Grand total {total} does not match taxable + taxes + round-off ({expected}); difference is {diff}. Tolerance is ₹0.05 and explicit round-off must be within ±₹1.00.",
        "total_amount",
    )


def _utc_key(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.max.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _check_duplicate_invoice(
    invoice: Invoice, session: Optional[Session]
) -> ValidationResult:
    sup = (invoice.supplier_gstin or "").strip().upper()
    inv_no = re.sub(r"[^A-Z0-9]", "", (invoice.invoice_number or "").upper())

    if session is None or not sup or not inv_no:
        return _result(
            invoice.id,
            "DUPLICATE_INVOICE",
            ValidationSeverity.ERROR,
            True,
            "No duplicate invoice detected.",
            "invoice_number",
        )

    current_doc = (
        session.get(Document, invoice.document_id)
        if invoice.document_id is not None
        else None
    )
    current_key = (
        _utc_key(current_doc.created_at if current_doc is not None else None),
        invoice.id if invoice.id is not None else float("inf"),
    )

    # Ignore REJECTED documents and only consider strictly EARLIER invoices as the original
    stmt = (
        select(Invoice, Document)
        .join(Document, Invoice.document_id == Document.id)  # type: ignore[arg-type]
        .where(
            Invoice.client_id == invoice.client_id,
            Invoice.financial_year_id == invoice.financial_year_id,
            func.upper(Invoice.supplier_gstin) == sup,
            Document.status != DocumentStatus.REJECTED,
        )
    )
    if invoice.id is not None:
        stmt = stmt.where(Invoice.id != invoice.id)

    current_is_approved = (
        current_doc is not None and current_doc.status == DocumentStatus.APPROVED
    )
    matches: list[tuple[bool, bool, tuple[datetime, int], Invoice]] = []
    for candidate, cand_doc in session.exec(stmt).all():
        cand_no = re.sub(r"[^A-Z0-9]", "", (candidate.invoice_number or "").upper())
        if cand_no != inv_no:
            continue
        cand_key = (
            _utc_key(cand_doc.created_at),
            candidate.id if candidate.id is not None else 0,
        )
        cand_is_approved = cand_doc.status == DocumentStatus.APPROVED
        if current_is_approved:
            # An approved invoice is the canonical copy: only an earlier approved
            # duplicate should exclude it; unapproved duplicates must not.
            qualifies = cand_is_approved and cand_key < current_key
        else:
            is_earlier = cand_key < current_key
            is_approved_later = cand_is_approved and cand_key > current_key
            qualifies = is_earlier or is_approved_later
        if qualifies:
            matches.append((not cand_is_approved, cand_is_approved, cand_key, candidate))

    if matches:
        # Prefer an already-approved invoice over unapproved duplicates, then earliest.
        matches.sort(key=lambda item: (item[0], item[2]))
        _prefer, cand_is_approved, _cand_key, matched = matches[0]
        qualifier = "already-approved invoice" if cand_is_approved else "invoice"
        return _result(
            invoice.id,
            "DUPLICATE_INVOICE",
            ValidationSeverity.ERROR,
            False,
            f"Duplicate invoice '{inv_no}' from supplier GSTIN '{sup}' already exists in this financial year ({qualifier} ID {matched.id}).",
            "invoice_number",
        )

    return _result(
        invoice.id,
        "DUPLICATE_INVOICE",
        ValidationSeverity.ERROR,
        True,
        f"Invoice '{inv_no}' is unique for this client and financial year.",
        "invoice_number",
    )


def _check_line_to_header_tax(invoice: Invoice, line_items: Sequence[LineItem]) -> ValidationResult:
    if not line_items:
        return _result(invoice.id, "LINE_TO_HEADER_TAX", ValidationSeverity.WARNING, False, "No line items are available for header reconciliation.", "line_items")
    taxable = _q2(sum((Decimal(li.taxable_amount) for li in line_items), Decimal("0")))
    expected_tax = _q2(sum((_q2(Decimal(li.taxable_amount) * Decimal(li.gst_rate) / Decimal("100")) for li in line_items), Decimal("0")))
    header_taxable = _q2(Decimal(invoice.taxable_value))
    header_tax = _q2(Decimal(invoice.cgst_amount) + Decimal(invoice.sgst_amount) + Decimal(invoice.igst_amount))
    # Allow up to ±0.02 per line item for independent line-level rounding (min ±0.05)
    tax_tol = max(Decimal("0.05"), Decimal("0.02") * len(line_items))
    ok = abs(taxable - header_taxable) <= Decimal("0.05") and abs(expected_tax - header_tax) <= tax_tol
    message = f"Line taxable total {taxable} vs header {header_taxable}; line GST by declared rates {expected_tax} vs header tax {header_tax} (tol ±{tax_tol})."
    return _result(invoice.id, "LINE_TO_HEADER_TAX", ValidationSeverity.ERROR, ok, message, "line_items")


def _check_required_fields(invoice: Invoice) -> list[ValidationResult]:
    results: list[ValidationResult] = []
    missing_fields: list[tuple[str, str]] = []

    if not (invoice.invoice_number or "").strip():
        missing_fields.append(("invoice_number", "Invoice number is missing or blank."))
    if invoice.invoice_date is None:
        missing_fields.append(("invoice_date", "Invoice date is missing or invalid."))
    if not (invoice.supplier_gstin or "").strip():
        missing_fields.append(("supplier_gstin", "Supplier GSTIN is missing or blank."))
    if invoice.taxable_value is None or _q2(Decimal(invoice.taxable_value)) == Decimal("0.00"):
        missing_fields.append(("taxable_value", "Taxable value is missing or zero."))
    if invoice.total_amount is None or _q2(Decimal(invoice.total_amount)) == Decimal("0.00"):
        missing_fields.append(("total_amount", "Total amount is missing or zero."))

    if not missing_fields:
        return [
            _result(
                invoice.id,
                "REQUIRED_FIELDS",
                ValidationSeverity.ERROR,
                True,
                "All required invoice fields are present.",
                None,
            )
        ]

    for field_name, message in missing_fields:
        results.append(
            _result(
                invoice.id,
                "REQUIRED_FIELDS",
                ValidationSeverity.ERROR,
                False,
                message,
                field_name,
            )
        )
    return results


_SUPPLIER_HEADER_TOKENS = {
    "ADDRESS",
    "AMOUNT",
    "AUTHORISED",
    "AUTHORIZED",
    "BILL",
    "BILLED",
    "BUYER",
    "BUYERS",
    "BY",
    "CESS",
    "CGST",
    "CODE",
    "CUSTOMER",
    "DATE",
    "DECLARATION",
    "DESC",
    "DESCRIPTION",
    "DETAILS",
    "DISCOUNT",
    "EMAIL",
    "GOODS",
    "GRAND",
    "GROSS",
    "GST",
    "GSTIN",
    "GSTN",
    "HSN",
    "IGST",
    "INVOICE",
    "ITEM",
    "ITEMS",
    "NAME",
    "NET",
    "NO",
    "NUMBER",
    "OFF",
    "PAN",
    "PARTICULAR",
    "PARTICULARS",
    "PAYABLE",
    "PHONE",
    "PRICE",
    "PRODUCT",
    "PRODUCTS",
    "QTY",
    "QUANTITY",
    "RATE",
    "RECEIVER",
    "REG",
    "ROUND",
    "SAC",
    "SELLER",
    "SERVICE",
    "SERVICES",
    "SGST",
    "SHIP",
    "SIGNATURE",
    "SIGNATORY",
    "SL",
    "SOLD",
    "SR",
    "STATE",
    "SUB",
    "SUBTOTAL",
    "SUPPLIER",
    "TAX",
    "TAXABLE",
    "TERMS",
    "TO",
    "TOTAL",
    "UIN",
    "UNIT",
    "UNITS",
    "UOM",
    "VALUE",
}
_SUPPLIER_HEADER_STOPWORDS = {"AND", "INR", "OF", "PER", "RS", "THE"}


def _normalize_supplier_name(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _is_table_header_like(value: str) -> bool:
    if any(sep in value for sep in ("|", "¦")):
        return True
    normalized = re.sub(r"[^A-Z0-9]+", " ", value.upper()).strip()
    if not normalized:
        return True
    tokens = normalized.split()
    headerish = _SUPPLIER_HEADER_TOKENS | _SUPPLIER_HEADER_STOPWORDS
    return all(token in headerish for token in tokens)


def _check_supplier_name(
    invoice: Invoice, client: Optional[Client] = None
) -> ValidationResult:
    raw = (invoice.supplier_name or "").strip()
    if not raw:
        return _result(
            invoice.id,
            "SUPPLIER_NAME_REQUIRED",
            ValidationSeverity.ERROR,
            False,
            "Supplier name is missing or blank.",
            "supplier_name",
        )
    if _is_table_header_like(raw):
        return _result(
            invoice.id,
            "SUPPLIER_NAME_REQUIRED",
            ValidationSeverity.ERROR,
            False,
            f"Supplier name '{raw}' looks like a table header, not a supplier name.",
            "supplier_name",
        )
    raw_upper = raw.upper()
    if GSTIN_FORMAT_RE.match(raw_upper) or (
        invoice.buyer_gstin and invoice.buyer_gstin.strip().upper() in raw_upper
    ):
        return _result(
            invoice.id,
            "SUPPLIER_NAME_REQUIRED",
            ValidationSeverity.ERROR,
            False,
            "Supplier name cannot be a GSTIN.",
            "supplier_name",
        )
    normalized = _normalize_supplier_name(raw)
    if client is not None and (
        normalized == _normalize_supplier_name(client.name or "")
        or (client.gstin and client.gstin.strip().upper() in raw_upper)
    ):
        return _result(
            invoice.id,
            "SUPPLIER_NAME_REQUIRED",
            ValidationSeverity.ERROR,
            False,
            f"Supplier name '{raw}' matches the client/buyer name or GSTIN instead of the supplier.",
            "supplier_name",
        )
    return _result(
        invoice.id,
        "SUPPLIER_NAME_REQUIRED",
        ValidationSeverity.ERROR,
        True,
        "Supplier name is present.",
        "supplier_name",
    )


def _check_buyer_gstin_checksum(invoice: Invoice) -> ValidationResult:
    buyer = (invoice.buyer_gstin or "").strip().upper()
    if len(buyer) != 15 or any(ch not in GSTIN_CHARSET for ch in buyer):
        return _result(
            invoice.id,
            "BUYER_GSTIN_CHECKSUM",
            ValidationSeverity.ERROR,
            False,
            f"Buyer GSTIN '{buyer}' is missing or invalid for Mod-36 checksum verification.",
            "buyer_gstin",
        )
    expected = compute_gstin_checksum(buyer[:14])
    actual = buyer[14]
    if actual == expected:
        return _result(
            invoice.id,
            "BUYER_GSTIN_CHECKSUM",
            ValidationSeverity.ERROR,
            True,
            f"Buyer GSTIN '{buyer}' passed Mod-36 checksum validation.",
            "buyer_gstin",
        )
    return _result(
        invoice.id,
        "BUYER_GSTIN_CHECKSUM",
        ValidationSeverity.ERROR,
        False,
        f"Buyer GSTIN '{buyer}' failed Mod-36 checksum (expected '{expected}', found '{actual}').",
        "buyer_gstin",
    )


def _check_buyer_gstin_match(
    invoice: Invoice, client: Optional[Client]
) -> ValidationResult:
    if client is None or not (client.gstin or "").strip():
        return _result(
            invoice.id,
            "BUYER_GSTIN_MATCH",
            ValidationSeverity.ERROR,
            True,
            "Client GSTIN check skipped (no client context provided).",
            "buyer_gstin",
        )
    buyer = (invoice.buyer_gstin or "").strip().upper()
    expected = client.gstin.strip().upper()
    if not buyer:
        return _result(
            invoice.id,
            "BUYER_GSTIN_MATCH",
            ValidationSeverity.ERROR,
            False,
            f"Buyer GSTIN is missing; expected client GSTIN '{expected}'.",
            "buyer_gstin",
        )
    if buyer != expected:
        return _result(
            invoice.id,
            "BUYER_GSTIN_MATCH",
            ValidationSeverity.ERROR,
            False,
            f"Buyer GSTIN '{buyer}' does not match assigned client '{client.name}' GSTIN '{expected}'.",
            "buyer_gstin",
        )
    return _result(
        invoice.id,
        "BUYER_GSTIN_MATCH",
        ValidationSeverity.ERROR,
        True,
        f"Buyer GSTIN '{buyer}' matches assigned client GSTIN.",
        "buyer_gstin",
    )


def _check_fy_date_range(
    invoice: Invoice, financial_year: Optional[FinancialYear]
) -> ValidationResult:
    if financial_year is None:
        return _result(
            invoice.id,
            "FY_DATE_RANGE",
            ValidationSeverity.ERROR,
            True,
            "Financial year date range check skipped (no FY context provided).",
            "invoice_date",
        )
    if invoice.invoice_date is None:
        return _result(
            invoice.id,
            "FY_DATE_RANGE",
            ValidationSeverity.ERROR,
            False,
            f"Invoice date is missing; expected a date within FY {financial_year.label} ({financial_year.start_date} to {financial_year.end_date}).",
            "invoice_date",
        )
    if financial_year.start_date <= invoice.invoice_date <= financial_year.end_date:
        return _result(
            invoice.id,
            "FY_DATE_RANGE",
            ValidationSeverity.ERROR,
            True,
            f"Invoice date {invoice.invoice_date} falls within FY {financial_year.label}.",
            "invoice_date",
        )
    return _result(
        invoice.id,
        "FY_DATE_RANGE",
        ValidationSeverity.ERROR,
        False,
        f"Invoice date {invoice.invoice_date} is outside FY {financial_year.label} ({financial_year.start_date} to {financial_year.end_date}).",
        "invoice_date",
    )


def _check_non_negative_amounts(invoice: Invoice) -> ValidationResult:
    fields = (
        "taxable_value",
        "cgst_amount",
        "sgst_amount",
        "igst_amount",
        "total_amount",
    )
    negatives = [
        f"{name} ({_q2(Decimal(getattr(invoice, name)))})"
        for name in fields
        if getattr(invoice, name) is not None
        and _q2(Decimal(getattr(invoice, name))) < Decimal("0.00")
    ]
    if negatives:
        return _result(
            invoice.id,
            "NON_NEGATIVE_AMOUNTS",
            ValidationSeverity.ERROR,
            False,
            "Negative monetary amounts are not allowed: " + ", ".join(negatives) + ".",
            negatives[0].split(" ")[0],
        )
    return _result(
        invoice.id,
        "NON_NEGATIVE_AMOUNTS",
        ValidationSeverity.ERROR,
        True,
        "All taxable, tax, and total amounts are non-negative.",
        None,
    )


def validate_invoice(
    invoice: Invoice,
    line_items: Sequence[LineItem],
    session: Optional[Session] = None,
    client: Optional[Client] = None,
    financial_year: Optional[FinancialYear] = None,
) -> list[ValidationResult]:
    if session is not None:
        if client is None and invoice.client_id is not None:
            client = session.get(Client, invoice.client_id)
        if financial_year is None and invoice.financial_year_id is not None:
            financial_year = session.get(FinancialYear, invoice.financial_year_id)

    results: list[ValidationResult] = []
    results.extend(_check_required_fields(invoice))
    results.append(_check_supplier_name(invoice, client))
    results.append(_check_non_negative_amounts(invoice))
    results.extend(_check_gstin_format(invoice))
    results.append(_check_gstin_checksum(invoice))
    results.append(_check_buyer_gstin_checksum(invoice))
    results.append(_check_buyer_gstin_match(invoice, client))
    results.append(_check_fy_date_range(invoice, financial_year))
    results.append(_check_pos_mismatch(invoice))
    results.append(_check_tax_split(invoice))
    results.append(_check_line_totals(invoice, line_items))
    results.append(_check_line_to_header_tax(invoice, line_items))
    results.append(_check_grand_total(invoice))
    results.append(_check_duplicate_invoice(invoice, session))
    return results
