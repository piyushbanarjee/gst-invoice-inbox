from collections.abc import Sequence
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Optional

from sqlalchemy import func
from sqlmodel import Session, select

from app.models.entities import Invoice, LineItem, ValidationResult, ValidationSeverity

GSTIN_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_FORMAT_RE = re.compile(
    r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"
)
STATE_CODE_RE = re.compile(r"^\s*(\d{2})")
VALID_STATE_CODES = {f"{n:02d}" for n in range(1, 39)} | {"97", "99"}

TAX_SPLIT_TOLERANCE = Decimal("0.01")
LINE_TOTAL_TOLERANCE = Decimal("0.05")
GRAND_TOTAL_TOLERANCE = Decimal("1.00")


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
            ValidationSeverity.ERROR,
            False,
            f"Place of Supply state code '{pos_code}' does not match buyer GSTIN state code '{buyer_state}'.",
            "place_of_supply",
        )

    return _result(
        invoice.id,
        "POS_MISMATCH",
        ValidationSeverity.ERROR,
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
    if diff <= GRAND_TOTAL_TOLERANCE:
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
        f"Grand total {total} does not match taxable + taxes + round-off ({expected}); difference is {diff}.",
        "total_amount",
    )


def _check_duplicate_invoice(
    invoice: Invoice, session: Optional[Session]
) -> ValidationResult:
    sup = (invoice.supplier_gstin or "").strip().upper()
    inv_no = (invoice.invoice_number or "").strip().upper()

    if session is None or not sup or not inv_no:
        return _result(
            invoice.id,
            "DUPLICATE_INVOICE",
            ValidationSeverity.ERROR,
            True,
            "No duplicate invoice detected.",
            "invoice_number",
        )

    stmt = select(Invoice).where(
        Invoice.client_id == invoice.client_id,
        Invoice.financial_year_id == invoice.financial_year_id,
        func.upper(Invoice.supplier_gstin) == sup,
        func.upper(Invoice.invoice_number) == inv_no,
    )
    if invoice.id is not None:
        stmt = stmt.where(Invoice.id != invoice.id)

    duplicate = session.exec(stmt).first()
    if duplicate is not None:
        return _result(
            invoice.id,
            "DUPLICATE_INVOICE",
            ValidationSeverity.ERROR,
            False,
            f"Duplicate invoice '{inv_no}' from supplier GSTIN '{sup}' already exists in this financial year (invoice ID {duplicate.id}).",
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


def validate_invoice(
    invoice: Invoice,
    line_items: Sequence[LineItem],
    session: Optional[Session] = None,
) -> list[ValidationResult]:
    results: list[ValidationResult] = []
    results.extend(_check_gstin_format(invoice))
    results.append(_check_gstin_checksum(invoice))
    results.append(_check_pos_mismatch(invoice))
    results.append(_check_tax_split(invoice))
    results.append(_check_line_totals(invoice, line_items))
    results.append(_check_grand_total(invoice))
    results.append(_check_duplicate_invoice(invoice, session))
    return results
