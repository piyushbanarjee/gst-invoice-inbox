from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import io
import json
import logging
import os
from pathlib import Path
import re
from typing import Optional

import httpx
from PIL import Image, ImageEnhance, ImageFilter, ImageOps
import pymupdf
import pytesseract

from app.schemas.invoice import ExtractedInvoice, ExtractedLineItem, ExtractionMethod

logger = logging.getLogger(__name__)

class ExtractionError(ValueError):
    """Raised when an uploaded PDF or image cannot be read or decoded."""


MIN_PDF_TEXT_CHARS = 40
MAX_PDF_PAGES = 20
OCR_CONFIG = "--psm 4"
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}
_OCR_KEYWORDS = ("invoice", "gstin", "total", "taxable", "cgst", "sgst", "igst")

_MONEY_TOKEN = r"-?\d[\d,]*(?:\.\d{1,2})?"
_SUMMARY_MONEY_TOKEN = r"-?\d{1,3}(?:[,. ]\d{2,3})+(?:[.,]?\s*\.\s*|[., ]+)\d{2}|-?\d[\d,]*(?:\.\s*\d{1,2})?"
_RATE_ANNOTATION_RE = re.compile(
    r"@?\s*\(\s*\d+(?:\.\d+)?\s*%\s*\)|@\s*\d+(?:\.\d+)?\s*%|\b\d+(?:\.\d+)?\s*%"
)
_INLINE_AMOUNT_RE = re.compile(
    rf"(?:Rs[.,]?\s*|INR\s*)?({_SUMMARY_MONEY_TOKEN})", re.IGNORECASE
)
_STANDALONE_AMOUNT_RE = re.compile(
    rf"^\s*[\|¦\[\]]?\s*(?:Rs[.,]?\s*|INR\s*)?({_SUMMARY_MONEY_TOKEN})\s*[\|¦\[\]]?\s*$",
    re.IGNORECASE,
)
_INVOICE_NO_RE = re.compile(
    r"(?:(?:Tax\s+)?Invoice\s*(?:No|Number|Ref)|Bill\s*No)\.?\s*[:\-]?\s*([A-Z0-9][A-Z0-9&/\-]*)",
    re.IGNORECASE,
)
_INVOICE_DATE_RE = re.compile(
    r"(?:Invoice\s*Date|Bill\s*Date|\bDated)\s*[:\-]?\s*(\d{4}-\d{2}-\d{2}|\d{2}[/\-]\d{2}[/\-]\d{4})",
    re.IGNORECASE,
)
_POS_RE = re.compile(
    r"(?:Place\s+of\s+Supply|Supply\s+State|\bPoS)\s*[:\-]\s*([^\n|]+)",
    re.IGNORECASE,
)
_LABELED_GSTIN_RE = re.compile(
    r"(?:GSTIN(?:/UIN)?|GSTN|GST\s*Reg(?:n|\.)?)\s*[:\-]?\s*([0-9A-Z\)]{15,16})(?=\s|$)",
    re.IGNORECASE,
)
_ANY_GSTIN_RE = re.compile(
    r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z])\b", re.IGNORECASE
)
_FOR_SIG_RE = re.compile(
    r"\bFor\s+([^\n|]+?)(?:\s{2,}|\s*\|\s*)Authori[sz]ed\s+Signatory",
    re.IGNORECASE,
)
_OCR_LINE_ITEM_RE = re.compile(
    r"^\s*[\|¦\[\]!]*\s*(?:(\d{1,2})[.,]?[\s\|¦\[\]!]+)?"
    r"([A-Za-z0-9][^\n]*?)\s*[\|¦\[\]!]*\s+"
    r"(\d{4,8})\s*[\|¦\[\]!]*\s+"
    r"(\d+(?:\.\d{1,2})?)\s*[\|¦\[\]!]*\s+"
    r"([\d,.]+\.\d{2})\s*[\|¦\[\]!]*\s+"
    r"([\d,.]+\.\d{2})\s*[\|¦\[\]!]*\s+"
    r"(\d{1,2}(?:\.\d{1,2})?)\s*%\s*[\|¦\[\]!]*\s+"
    r"([\d,.]+\.\d{2})\s*[\|¦\[\]!.\s]*$"
)
_HEADER_STOP_WORDS = (
    "terms & declaration",
    "terms and declaration",
    "declaration:",
    "taxable value",
)
_SUMMARY_LABELS: list[tuple[str, str]] = [
    (
        "taxable_value",
        r"(?:Taxable\s*(?:Value|Amt|Amount)|Subtotal\s*\(\s*Taxable\s*\)|Net\s*Taxable|Total\s*Before\s*Tax)",
    ),
    ("cgst_amount", r"(?:\bCGST\b|Central\s*Tax)"),
    ("sgst_amount", r"(?:\bSGST\b|State\s*Tax)"),
    ("igst_amount", r"(?:\bIGST\b|[\\|1lI]G[Ss][Tt]\b|Integrated\s*Tax)"),
    ("round_off", r"(?:Round[\s\-]*Off|Rounding|\bAdj(?:ustment)?\b)"),
    (
        "total_amount",
        r"(?:(?:Grand|Invoice)\s*Total(?:\s*\(\s*(?:INR|Rs\.?)\s*\))?|Payable\s*Amount(?:\s*\(\s*(?:INR|Rs\.?)\s*\))?|Total\s*Amount(?:\s*\(\s*(?:INR|Rs\.?)\s*\))?|Total\s*\(\s*(?:INR|Rs\.?)\s*\)(?=\s*[:\-]|\s+(?:Rs|INR|-?\d)))",
    ),
]


def _normalize_ocr_gstin(raw: str) -> str:
    """Fix common Tesseract confusion in GSTIN digit slots without altering check digit."""
    token = raw.strip().upper()
    if len(token) == 16 and token.startswith(("0O", "O0", "00")):
        token = "0" + token[2:]
    if len(token) != 15:
        return token
    chars = list(token)
    for idx in (0, 1, 7, 8, 9, 10):
        if chars[idx] == "O":
            chars[idx] = "0"
    return "".join(chars)


def _extract_igst_between_sgst_and_roundoff(lines: list[str]) -> Decimal:
    """Fallback when OCR severely mangles the 'IGST' label (e.g. 'lest')."""
    sgst_idx: Optional[int] = None
    round_idx: Optional[int] = None
    for idx, line in enumerate(lines):
        if sgst_idx is None and re.search(r"\bSGST\b", line, re.IGNORECASE):
            sgst_idx = idx
        elif sgst_idx is not None and re.search(r"Round\s*Off", line, re.IGNORECASE):
            round_idx = idx
            break
    if sgst_idx is not None and round_idx is not None and round_idx - sgst_idx <= 3:
        for mid in range(sgst_idx + 1, round_idx):
            m = re.search(r"Rs[.,]?\s*(" + _MONEY_TOKEN + r")", lines[mid], re.IGNORECASE)
            if m:
                return _to_decimal(m.group(1))
    return Decimal("0.00")


def _q2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _to_decimal(raw: str) -> Decimal:
    cleaned = raw.strip().rstrip("|¦][")
    # Collapse spaces around decimal dot (e.g. "1 057. 05" -> "1057.05")
    cleaned = re.sub(r"\s*\.\s*", ".", cleaned)
    # Handle OCR space before final paise digits (e.g. "48.959 80" -> "48.959.80")
    cleaned = re.sub(r"\s+(\d{2})$", r".\1", cleaned)
    cleaned = cleaned.replace(",", "").replace(" ", "")
    # Handle OCR thousands-separator dot glitches (e.g. "15.130.17" -> "15130.17")
    if cleaned.count(".") > 1:
        parts = cleaned.split(".")
        cleaned = "".join(parts[:-1]) + "." + parts[-1]
    try:
        return _q2(Decimal(cleaned))
    except InvalidOperation:
        return Decimal("0.00")


def _parse_date(raw: str) -> Optional[date]:
    raw = raw.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _estimate_skew_angle(gray: Image.Image) -> float:
    """Estimate small tilt (-3° to +3°) using horizontal projection-profile variance."""
    w, h = gray.size
    if w < 100 or h < 100:
        return 0.0
    scale = 400 / max(w, 1)
    small = gray.resize((int(w * scale), int(h * scale)), Image.Resampling.BILINEAR)
    sw, sh = small.size
    # Ignore outer margins to avoid skewed desk/scanner borders
    crop = small.crop((int(sw * 0.1), int(sh * 0.08), int(sw * 0.9), int(sh * 0.92)))
    bw = crop.point(lambda p: 1 if p < 180 else 0, mode="L")

    def _row_variance(angle: float) -> int:
        rot = bw.rotate(angle, resample=Image.Resampling.NEAREST, fillcolor=0)
        rw, rh = rot.size
        data = rot.tobytes()
        total = 0
        for y in range(rh):
            s = sum(data[y * rw : (y + 1) * rw])
            total += s * s
        return total

    best_angle = 0.0
    best_score = _row_variance(0.0)
    for step in range(-30, 31, 2):  # -3.0° to +3.0° in 0.2° steps
        if step == 0:
            continue
        angle = step / 10.0
        score = _row_variance(angle)
        if score > best_score:
            best_score, best_angle = score, angle

    # Fine refinement around coarse peak (±0.25° in 0.05° steps)
    center = best_angle
    for step in range(-5, 6):
        if step == 0:
            continue
        angle = round(center + step * 0.05, 2)
        score = _row_variance(angle)
        if score > best_score:
            best_score, best_angle = score, angle

    return best_angle


def _preprocess_image_for_ocr(image: Image.Image) -> Image.Image:
    img = ImageOps.exif_transpose(image)
    gray = ImageOps.grayscale(img)
    if gray.width < 1000:
        scale = 1240 / max(gray.width, 1)
        gray = gray.resize(
            (int(gray.width * scale), int(gray.height * scale)),
            resample=Image.Resampling.BICUBIC,
        )
    skew_angle = _estimate_skew_angle(gray)
    if abs(skew_angle) >= 0.15:
        gray = gray.rotate(
            skew_angle,
            resample=Image.Resampling.BICUBIC,
            expand=False,
            fillcolor=255,
        )
    gray = gray.filter(ImageFilter.UnsharpMask(radius=1.0, percent=120, threshold=3))
    return ImageEnhance.Contrast(gray).enhance(1.3)


def _ocr_text_score(text: str) -> int:
    lowered = text.lower()
    keyword_hits = sum(1 for kw in _OCR_KEYWORDS if kw in lowered)
    alnum_count = sum(1 for ch in text if ch.isalnum())
    return keyword_hits * 200 + alnum_count


def _ocr_image(image: Image.Image) -> str:
    processed = _preprocess_image_for_ocr(image)
    best_text = pytesseract.image_to_string(processed, config=OCR_CONFIG)
    best_score = _ocr_text_score(best_text)

    # Fast path when upright OCR already yielded clear invoice text
    lowered = best_text.lower()
    if len(best_text.strip()) >= 80 and sum(1 for kw in _OCR_KEYWORDS if kw in lowered) >= 2:
        return best_text

    # Try Tesseract OSD angle hint first for rotated photos without EXIF tags
    tried_angles = {0}
    try:
        osd = pytesseract.image_to_osd(processed)
        angle_match = re.search(r"Rotate:\s*(\d+)", osd)
        if angle_match:
            angle = int(angle_match.group(1)) % 360
            if angle in (90, 180, 270):
                tried_angles.add(angle)
                rotated = processed.rotate(-angle, expand=True)
                candidate = pytesseract.image_to_string(rotated, config=OCR_CONFIG)
                score = _ocr_text_score(candidate)
                if score > best_score:
                    best_text, best_score = candidate, score
    except Exception:
        pass

    # Fallback: try remaining orthogonal rotations when text yield is still weak
    if len(best_text.strip()) < 80 or sum(1 for kw in _OCR_KEYWORDS if kw in best_text.lower()) < 2:
        for angle in (90, 180, 270):
            if angle in tried_angles:
                continue
            rotated = processed.rotate(-angle, expand=True)
            candidate = pytesseract.image_to_string(rotated, config=OCR_CONFIG)
            score = _ocr_text_score(candidate)
            if score > best_score:
                best_text, best_score = candidate, score

    return best_text


def _extract_raw_text(
    file_path: Path, mime_type: Optional[str] = None
) -> tuple[str, ExtractionMethod]:
    suffix = file_path.suffix.lower()
    is_pdf = suffix == ".pdf" or mime_type == "application/pdf"

    if is_pdf:
        try:
            with pymupdf.open(file_path) as doc:
                if doc.page_count == 0:
                    raise ExtractionError(f"PDF '{file_path.name}' contains no pages.")
                if doc.page_count > MAX_PDF_PAGES:
                    raise ExtractionError(f"PDF exceeds the {MAX_PDF_PAGES}-page processing limit.")
                text_parts = [page.get_text("text") for page in doc]
                combined = "\n".join(text_parts).strip()
                if len(combined) >= MIN_PDF_TEXT_CHARS:
                    return combined, "pdf_text"

                # Scanned PDF fallback: rasterize pages and run Tesseract OCR
                ocr_parts: list[str] = []
                for page in doc:
                    pixmap = page.get_pixmap(dpi=250)
                    page_img = Image.open(io.BytesIO(pixmap.tobytes("png")))
                    ocr_parts.append(_ocr_image(page_img))
                return "\n".join(ocr_parts).strip(), "tesseract_ocr"
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError("Corrupt or unreadable PDF.") from exc

    if suffix in IMAGE_EXTENSIONS or (mime_type and mime_type.startswith("image/")):
        try:
            with Image.open(file_path) as img:
                img.load()
                return _ocr_image(img).strip(), "tesseract_ocr"
        except Exception as exc:
            raise ExtractionError("Corrupt or unreadable image.") from exc

    raise ExtractionError(f"Unsupported file type for extraction: {file_path.name}")


def _extract_summary_amount(lines: list[str], label_pattern: str) -> Decimal:
    regex = re.compile(label_pattern, re.IGNORECASE)
    for idx, line in enumerate(lines):
        match = regex.search(line)
        if not match:
            continue
        remainder = _RATE_ANNOTATION_RE.sub(" ", line[match.end() :])
        # Same-line format (common in OCR and single-line tables)
        amt_match = _INLINE_AMOUNT_RE.search(remainder)
        if amt_match:
            return _to_decimal(amt_match.group(1))
        # Stacked-line format (common in PyMuPDF extraction)
        for next_idx in range(idx + 1, min(idx + 4, len(lines))):
            next_line = lines[next_idx].strip()
            if not next_line:
                continue
            standalone = _STANDALONE_AMOUNT_RE.match(next_line)
            if standalone:
                return _to_decimal(standalone.group(1))
            break
    return Decimal("0.00")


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

_BUYER_LABEL_RE = re.compile(
    r"^\s*(?:Billed\s+To|Bill\s+To|Invoice\s+To|Buyer\s+Name|Buyer\s+Details|Customer\s+Details)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)
_SUPPLIER_LABEL_RE = re.compile(
    r"^\s*(?:Sold\s+By|Seller\s+Details|Seller\s+Name|Seller|Supplier\s+Name|Supplier|Vendor\s+Name|Vendor)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)
_PARTY_GST_RE = re.compile(
    r"\s*(?:\|\s*)?(?:GSTIN|GSTN|GST\s*Reg(?:n|\.)?|GST\s*No\.?|State\s*Code)\s*[:.\-]?.*$",
    re.IGNORECASE,
)


def _normalize_name(value: str) -> str:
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


def _clean_party_name(
    raw: Optional[str],
    *,
    supplier_gstin: Optional[str] = None,
    buyer_gstin: Optional[str] = None,
    buyer_names: Sequence[str] = (),
) -> Optional[str]:
    if not raw:
        return None
    value = raw.replace("\u00a0", " ").strip()
    # Drop any trailing GSTIN / GST registration / State Code fragment on the same line.
    value = _PARTY_GST_RE.sub("", value).strip(" |,;:-")
    value = re.sub(r"\s+", " ", value).strip()
    if not value or len(value) > 120:
        return None
    if _ANY_GSTIN_RE.search(value):
        return None
    if buyer_gstin and buyer_gstin.strip().upper() in value.upper():
        return None
    if re.search(r"\bGST(?:IN|N|IN)?\b|\bGST\s*Reg\b|\bState\s+Code\b", value, re.IGNORECASE):
        return None
    if _is_table_header_like(value):
        return None
    if any(_normalize_name(value) == _normalize_name(name) for name in buyer_names if name):
        return None
    # A company/person name must contain at least one letter.
    if not re.search(r"[A-Za-z]", value):
        return None
    return value


def _nearest_gstin(lines: list[str], start_idx: int, window: int = 4) -> Optional[str]:
    for line in lines[start_idx : start_idx + window]:
        match = _ANY_GSTIN_RE.search(line)
        if match:
            return match.group(1).upper()
    return None


def _extract_supplier_and_buyer_names(
    lines: list[str],
    supplier_gstin: Optional[str] = None,
    buyer_gstin: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    supplier_name: Optional[str] = None
    buyer_name: Optional[str] = None
    buyer_names: list[str] = []

    for line in lines:
        buyer_match = _BUYER_LABEL_RE.match(line)
        if buyer_match:
            candidate = _clean_party_name(
                buyer_match.group(1),
                supplier_gstin=supplier_gstin,
                buyer_gstin=buyer_gstin,
            )
            if candidate:
                if buyer_name is None:
                    buyer_name = candidate
                buyer_names.append(candidate)

    full_text = "\n".join(lines)
    sig_match = _FOR_SIG_RE.search(full_text)
    if sig_match:
        supplier_name = _clean_party_name(
            sig_match.group(1),
            supplier_gstin=supplier_gstin,
            buyer_gstin=buyer_gstin,
            buyer_names=buyer_names,
        )

    if supplier_name is None:
        for line in lines:
            supplier_match = _SUPPLIER_LABEL_RE.match(line)
            if not supplier_match:
                continue
            candidate = _clean_party_name(
                supplier_match.group(1),
                supplier_gstin=supplier_gstin,
                buyer_gstin=buyer_gstin,
                buyer_names=buyer_names,
            )
            if candidate:
                supplier_name = candidate
                break

    # Stacked PDF layout: "SUPPLIER (FROM)" / "BILL TO (BUYER)" followed by names
    if supplier_name is None:
        for idx, line in enumerate(lines):
            upper = line.upper()
            if "SUPPLIER" not in upper or idx + 1 >= len(lines):
                continue
            # Inline labels are handled above; supplier names in swapped two-column
            # party blocks are not directly below "(SUPPLIER)" and must not be guessed.
            if ":" in line or "(SUPPLIER)" in upper or "SOLD BY" in upper:
                continue
            cursor = idx + 1
            while (
                cursor + 1 < len(lines)
                and "BUYER" in lines[cursor].upper()
                and ":" not in lines[cursor]
            ):
                cursor += 1
            candidate_line = lines[cursor].strip()
            candidate = _clean_party_name(
                candidate_line,
                supplier_gstin=supplier_gstin,
                buyer_gstin=buyer_gstin,
                buyer_names=buyer_names,
            )
            if candidate:
                nearby_gstin = _nearest_gstin(lines, cursor)
                if (
                    buyer_gstin
                    and nearby_gstin
                    and nearby_gstin == buyer_gstin.strip().upper()
                    and nearby_gstin != (supplier_gstin or "").strip().upper()
                ):
                    candidate = None
            if candidate:
                supplier_name = candidate
                # Buyer name typically appears right after the supplier's State Code line
                for scan in range(cursor, min(cursor + 12, len(lines))):
                    if lines[scan].strip().lower().startswith("state code"):
                        if scan + 1 < len(lines) and buyer_name is None:
                            buyer_candidate = _clean_party_name(
                                lines[scan + 1].strip(),
                                supplier_gstin=supplier_gstin,
                                buyer_gstin=buyer_gstin,
                            )
                            if buyer_candidate and not buyer_candidate.startswith("#"):
                                buyer_name = buyer_candidate
                                buyer_names.append(buyer_candidate)
                        break
                break

    if supplier_name and buyer_name and _normalize_name(supplier_name) == _normalize_name(buyer_name):
        supplier_name = None

    return supplier_name, buyer_name


def _parse_ocr_line_items(lines: list[str]) -> list[ExtractedLineItem]:
    items: list[ExtractedLineItem] = []
    for line in lines:
        m = _OCR_LINE_ITEM_RE.match(line)
        if not m:
            continue
        desc = m.group(2).strip(" |")
        hsn = m.group(3).strip()
        items.append(
            ExtractedLineItem(
                description=desc,
                hsn_sac=hsn,
                quantity=_to_decimal(m.group(4)),
                unit_price=_to_decimal(m.group(5)),
                taxable_amount=_to_decimal(m.group(6)),
                gst_rate=_to_decimal(m.group(7)),
                line_total=_to_decimal(m.group(8)),
            )
        )
    return items


def _parse_stacked_pdf_line_items(lines: list[str]) -> list[ExtractedLineItem]:
    # Locate the table header end ("Total (Rs.)")
    start_idx: Optional[int] = None
    for idx, line in enumerate(lines):
        if line.strip().lower().startswith("total (rs"):
            start_idx = idx + 1
            break
    if start_idx is None:
        return []

    block: list[str] = []
    for line in lines[start_idx:]:
        lowered = line.strip().lower()
        if any(lowered.startswith(stop) for stop in _HEADER_STOP_WORDS):
            break
        if line.strip():
            block.append(line.strip())

    items: list[ExtractedLineItem] = []
    idx = 0
    while idx < len(block):
        if not re.fullmatch(r"\d{1,2}", block[idx]):
            idx += 1
            continue
        idx += 1
        desc_parts: list[str] = []
        while idx < len(block) and not re.fullmatch(r"\d{4,8}", block[idx]):
            desc_parts.append(block[idx])
            idx += 1
        if idx + 5 >= len(block):
            break
        hsn = block[idx]
        qty_raw = block[idx + 1]
        rate_raw = block[idx + 2]
        taxable_raw = block[idx + 3]
        gst_raw = block[idx + 4].rstrip("%").strip()
        total_raw = block[idx + 5]
        idx += 6
        items.append(
            ExtractedLineItem(
                description=" ".join(desc_parts).strip(),
                hsn_sac=hsn,
                quantity=_to_decimal(qty_raw),
                unit_price=_to_decimal(rate_raw),
                taxable_amount=_to_decimal(taxable_raw),
                gst_rate=_to_decimal(gst_raw),
                line_total=_to_decimal(total_raw),
            )
        )
    return items


def parse_invoice_text(
    raw_text: str, extraction_method: ExtractionMethod
) -> ExtractedInvoice:
    lines = [line.rstrip() for line in raw_text.splitlines() if line.strip()]
    warnings: list[str] = []

    inv_no_match = _INVOICE_NO_RE.search(raw_text)
    invoice_number = inv_no_match.group(1).strip() if inv_no_match else None
    if invoice_number is None:
        warnings.append("Could not detect invoice number.")

    date_match = _INVOICE_DATE_RE.search(raw_text)
    invoice_date = _parse_date(date_match.group(1)) if date_match else None
    if invoice_date is None:
        warnings.append("Could not detect invoice date.")

    pos_match = _POS_RE.search(raw_text)
    place_of_supply = pos_match.group(1).strip(" |") if pos_match else None

    gstins = [m.upper() for m in _LABELED_GSTIN_RE.findall(raw_text)]
    if extraction_method == "tesseract_ocr":
        gstins = [_normalize_ocr_gstin(g) for g in gstins]
    if not gstins:
        gstins = [m.upper() for m in _ANY_GSTIN_RE.findall(raw_text)]
    # When buyer section appears before supplier section (swapped columns or OCR order), swap GSTINs
    upper_text = raw_text.upper()
    buyer_markers = [
        m.start()
        for pat in (r"\bBILL\s+TO\b", r"\bBILLED\s+TO\b", r"\bINVOICE\s+TO\b", r"\bCUSTOMER\s+DETAILS\b")
        if (m := re.search(pat, upper_text))
    ]
    sup_markers = [
        m.start()
        for pat in (r"\bSUPPLIER\b", r"\bSOLD\s+BY\b", r"\bSELLER\s+DETAILS\b")
        if (m := re.search(pat, upper_text))
    ]
    bill_idx = min(buyer_markers) if buyer_markers else -1
    sup_idx = min(sup_markers) if sup_markers else -1
    if len(gstins) >= 2 and 0 <= bill_idx < sup_idx:
        gstins[0], gstins[1] = gstins[1], gstins[0]
    supplier_gstin = gstins[0] if len(gstins) >= 1 else None
    buyer_gstin = gstins[1] if len(gstins) >= 2 else None

    supplier_name, buyer_name = _extract_supplier_and_buyer_names(
        lines,
        supplier_gstin=supplier_gstin,
        buyer_gstin=buyer_gstin,
    )

    amounts = {
        field: _extract_summary_amount(lines, pattern)
        for field, pattern in _SUMMARY_LABELS
    }
    if (
        extraction_method == "tesseract_ocr"
        and amounts["igst_amount"] == Decimal("0.00")
        and amounts["cgst_amount"] == Decimal("0.00")
        and amounts["sgst_amount"] == Decimal("0.00")
    ):
        amounts["igst_amount"] = _extract_igst_between_sgst_and_roundoff(lines)

    if extraction_method == "pdf_text":
        line_items = _parse_stacked_pdf_line_items(lines)
        if not line_items:
            line_items = _parse_ocr_line_items(lines)
    else:
        line_items = _parse_ocr_line_items(lines)
        if not line_items:
            line_items = _parse_stacked_pdf_line_items(lines)

    if not line_items:
        warnings.append("No line items could be parsed from invoice text.")

    return ExtractedInvoice(
        supplier_name=supplier_name,
        supplier_gstin=supplier_gstin,
        buyer_name=buyer_name,
        buyer_gstin=buyer_gstin,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        place_of_supply=place_of_supply,
        taxable_value=amounts["taxable_value"],
        cgst_amount=amounts["cgst_amount"],
        sgst_amount=amounts["sgst_amount"],
        igst_amount=amounts["igst_amount"],
        round_off=amounts["round_off"],
        total_amount=amounts["total_amount"],
        line_items=line_items,
        extraction_method=extraction_method,
        raw_text=raw_text,
        warnings=warnings,
    )


def _extract_with_ollama(
    raw_text: str, extraction_method: ExtractionMethod
) -> Optional[ExtractedInvoice]:
    """Optional structured extraction hook via local Ollama server."""
    base_url = os.getenv("OLLAMA_BASE_URL", "").strip().rstrip("/")
    model = os.getenv("OLLAMA_MODEL", "").strip()
    if not base_url or not model:
        return None

    schema_hint = {
        "supplier_name": "string or null",
        "supplier_gstin": "15-char string or null",
        "buyer_name": "string or null",
        "buyer_gstin": "15-char string or null",
        "invoice_number": "string or null",
        "invoice_date": "YYYY-MM-DD or null",
        "place_of_supply": "string like 27-Maharashtra or null",
        "taxable_value": "decimal string",
        "cgst_amount": "decimal string",
        "sgst_amount": "decimal string",
        "igst_amount": "decimal string",
        "round_off": "decimal string",
        "total_amount": "decimal string",
        "line_items": [
            {
                "description": "string",
                "hsn_sac": "string or null",
                "quantity": "decimal string",
                "unit_price": "decimal string",
                "taxable_amount": "decimal string",
                "gst_rate": "decimal string",
                "line_total": "decimal string",
            }
        ],
    }
    prompt = (
        "Extract Indian GST invoice fields as strict JSON matching this schema:\n"
        f"{json.dumps(schema_hint)}\n\n"
        "Return only valid JSON.\n\n"
        f"INVOICE TEXT:\n{raw_text}"
    )
    try:
        resp = httpx.post(
            f"{base_url}/api/generate",
            json={
                "model": model,
                "prompt": prompt,
                "format": ExtractedInvoice.model_json_schema(),
                "stream": False,
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        payload = json.loads(resp.json().get("response", "{}"))
        payload["extraction_method"] = extraction_method
        payload["raw_text"] = raw_text
        payload["llm_provider"] = f"ollama:{model}"
        return ExtractedInvoice.model_validate(payload)
    except Exception as exc:
        logger.warning("Ollama extraction unavailable, falling back to regex: %s", exc)
        return None


def extract(
    file_path: Path | str,
    mime_type: Optional[str] = None,
    use_llm: bool = True,
) -> ExtractedInvoice:
    path = Path(file_path)
    raw_text, method = _extract_raw_text(path, mime_type=mime_type)

    if use_llm:
        llm_result = _extract_with_ollama(raw_text, method)
        if llm_result is not None:
            return llm_result

    return parse_invoice_text(raw_text, method)
