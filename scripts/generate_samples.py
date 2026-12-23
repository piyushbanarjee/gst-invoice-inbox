"""Generate 150 synthetic GST invoices (100 PDFs, 50 PNGs) with ground truth."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import random
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_DIR = REPO_ROOT / "sample_data"
PDF_DIR = SAMPLE_DIR / "pdfs"
IMG_DIR = SAMPLE_DIR / "images"
GROUND_TRUTH_PATH = SAMPLE_DIR / "ground_truth.json"

GSTIN_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

STATES: dict[str, tuple[str, list[str]]] = {
    "27": ("Maharashtra", ["Mumbai", "Pune", "Thane"]),
    "07": ("Delhi", ["New Delhi", "Dwarka", "Okhla"]),
    "29": ("Karnataka", ["Bengaluru", "Mysuru", "Hubballi"]),
    "19": ("West Bengal", ["Kolkata", "Howrah", "Salt Lake"]),
    "24": ("Gujarat", ["Ahmedabad", "Surat", "Vadodara"]),
}

STATE_CODES = list(STATES.keys())

SUPPLIER_TEMPLATES: list[tuple[str, str, str]] = [
    ("Apex Industrial Supplies Pvt Ltd", "27", "AAACA1234B"),
    ("Deccan Precision Tools LLP", "27", "AABCD5678E"),
    ("Sahyadri Packaging Solutions", "27", "AABCS9012F"),
    ("Capital Office Systems Pvt Ltd", "07", "AAACC3456G"),
    ("Indraprastha Paper Traders", "07", "AABCI7890H"),
    ("Yamuna Electricals & Cables", "07", "AABCY2345J"),
    ("Cauvery Tech Components Pvt Ltd", "29", "AAACC6789K"),
    ("Vijayanagar Logistics LLP", "29", "AABCV0123L"),
    ("Silicon Valley Print House", "29", "AABCS4567M"),
    ("Hooghly Chemical Corp", "19", "AAACH8901N"),
    ("Bengal Steel & Alloys Pvt Ltd", "19", "AABCB2345P"),
    ("Eastern Medical Distributors", "19", "AABCE6789Q"),
    ("Sabarmati Textiles Pvt Ltd", "24", "AAACS1234R"),
    ("Saurashtra Polymer Works", "24", "AABCS5678T"),
    ("Narmada Engineering Services", "24", "AABCN9012U"),
]

BUYER_TEMPLATES: list[tuple[str, str, str]] = [
    ("Shree Ganesh Retail Pvt Ltd", "27", "AAECS1122A"),
    ("Metro Healthcare Clinics LLP", "07", "AAECM3344B"),
    ("Kaveri Foods & Beverages", "29", "AAECK5566C"),
    ("Sonar Bangla Manufacturing", "19", "AAECS7788D"),
    ("Kutch Agro Exports Pvt Ltd", "24", "AAECK9900E"),
]

CATALOG: list[tuple[str, str, int, int, int]] = [
    ("Corrugated Shipping Boxes (5-Ply)", "4819", 45, 180, 12),
    ("Industrial Hydraulic Oil (20L Drum)", "2710", 2800, 4600, 18),
    ("LED High-Bay Light Fixture 100W", "9405", 1450, 2900, 18),
    ("A4 Copier Paper 75 GSM (Case)", "4802", 1650, 2400, 12),
    ("Stainless Steel Fastener Kit", "7318", 320, 950, 18),
    ("Thermal Barcode Labels (Roll)", "4821", 180, 450, 12),
    ("Cloud Server Hosting Service", "9983", 4500, 18000, 18),
    ("Annual Equipment Maintenance", "9987", 6000, 22000, 18),
    ("Cotton Twill Fabric Roll (50m)", "5208", 3200, 7500, 5),
    ("PVC Insulated Copper Cable (90m)", "8544", 1900, 4200, 18),
    ("Disposable Surgical Gloves (Box)", "4015", 220, 580, 12),
    ("Freight & Goods Transport Service", "9965", 2500, 9500, 5),
    ("CNC Carbide Cutting Insert Set", "8209", 1100, 3400, 18),
    ("Toner Cartridge LaserJet Pro", "8443", 1250, 3100, 28),
    ("Food-Grade Packaging Pouches", "3923", 400, 1200, 18),
    ("Accounting & Audit Consultancy", "9982", 8000, 25000, 18),
]

TOTAL_PDFS = 100
TOTAL_IMAGES = 50
ERROR_COUNTS_PDF: dict[str, int] = {
    "GSTIN_CHECKSUM": 7,
    "TAX_SPLIT": 7,
    "WRONG_TOTAL": 7,
    "POS_MISMATCH": 3,
    "DUPLICATE_INVOICE": 3,
}
ERROR_COUNTS_IMG: dict[str, int] = {
    "GSTIN_CHECKSUM": 3,
    "TAX_SPLIT": 3,
    "WRONG_TOTAL": 3,
    "POS_MISMATCH": 2,
    "DUPLICATE_INVOICE": 2,
}


def q2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def fmt_dec(value: Decimal) -> str:
    return f"{q2(value):.2f}"


def fmt_inr(value: Decimal) -> str:
    return f"{q2(value):,.2f}"


def compute_gstin_checksum(gstin14: str) -> str:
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


def make_gstin(state_code: str, pan: str, entity_num: str = "1") -> str:
    prefix = f"{state_code}{pan.upper()}{entity_num}Z"
    return prefix + compute_gstin_checksum(prefix)


def is_valid_gstin(gstin: str) -> bool:
    if len(gstin) != 15:
        return False
    gstin = gstin.upper()
    if any(ch not in GSTIN_CHARSET for ch in gstin):
        return False
    return gstin[14] == compute_gstin_checksum(gstin[:14])


def corrupt_gstin_checksum(gstin: str, rng: random.Random) -> tuple[str, str]:
    orig = gstin[14]
    candidates = [ch for ch in GSTIN_CHARSET if ch != orig]
    bad = rng.choice(candidates)
    return gstin[:14] + bad, f"Changed check digit '{orig}' to '{bad}'"


@dataclass
class LineItemData:
    description: str
    hsn_sac: str
    quantity: Decimal
    unit_price: Decimal
    taxable_amount: Decimal
    gst_rate: Decimal
    line_total: Decimal

    def to_json(self) -> dict[str, str]:
        return {
            "description": self.description,
            "hsn_sac": self.hsn_sac,
            "quantity": fmt_dec(self.quantity),
            "unit_price": fmt_dec(self.unit_price),
            "taxable_amount": fmt_dec(self.taxable_amount),
            "gst_rate": fmt_dec(self.gst_rate),
            "line_total": fmt_dec(self.line_total),
        }


@dataclass
class InvoiceData:
    id: int
    file_type: str
    relative_path: str
    supplier_name: str
    supplier_address: str
    supplier_gstin: str
    supplier_state_code: str
    buyer_name: str
    buyer_address: str
    buyer_gstin: str
    buyer_state_code: str
    invoice_number: str
    invoice_date: str
    place_of_supply_code: str
    place_of_supply: str
    line_items: list[LineItemData]
    taxable_value: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    round_off: Decimal
    total_amount: Decimal
    planted_errors: list[str]
    error_details: str | None = None
    duplicate_of: str | None = None
    image_effects: dict[str, float | bool] | None = None

    def to_ground_truth(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "relative_path": self.relative_path,
            "file_type": self.file_type,
            "supplier_name": self.supplier_name,
            "supplier_gstin": self.supplier_gstin,
            "buyer_name": self.buyer_name,
            "buyer_gstin": self.buyer_gstin,
            "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date,
            "place_of_supply": self.place_of_supply,
            "place_of_supply_code": self.place_of_supply_code,
            "taxable_value": fmt_dec(self.taxable_value),
            "cgst_amount": fmt_dec(self.cgst_amount),
            "sgst_amount": fmt_dec(self.sgst_amount),
            "igst_amount": fmt_dec(self.igst_amount),
            "round_off": fmt_dec(self.round_off),
            "total_amount": fmt_dec(self.total_amount),
            "line_items": [item.to_json() for item in self.line_items],
            "planted_errors": list(self.planted_errors),
            "error_details": self.error_details,
            "duplicate_of": self.duplicate_of,
        }
        if self.image_effects is not None:
            data["image_effects"] = self.image_effects
        return data


def make_address(state_code: str, rng: random.Random) -> str:
    state_name, cities = STATES[state_code]
    city = rng.choice(cities)
    plot = rng.randint(12, 480)
    sector = rng.randint(1, 24)
    pin_prefix = {"27": "400", "07": "110", "29": "560", "19": "700", "24": "380"}[
        state_code
    ]
    pin = f"{pin_prefix}{rng.randint(1, 99):03d}"
    return f"Plot {plot}, Industrial Area Sec-{sector}, {city}, {state_name} - {pin}"


def build_base_invoice(
    inv_id: int,
    file_type: str,
    relative_path: str,
    rng: random.Random,
    seq_counters: dict[str, int],
    force_interstate: bool | None = None,
) -> InvoiceData:
    supplier_name, sup_state, sup_pan = rng.choice(SUPPLIER_TEMPLATES)
    sup_gstin = make_gstin(sup_state, sup_pan, "1")

    if force_interstate is True:
        buyer_choices = [b for b in BUYER_TEMPLATES if b[1] != sup_state]
    elif force_interstate is False:
        buyer_choices = [b for b in BUYER_TEMPLATES if b[1] == sup_state]
    else:
        buyer_choices = BUYER_TEMPLATES

    buyer_name, buy_state, buy_pan = rng.choice(buyer_choices)
    buy_gstin = make_gstin(buy_state, buy_pan, "1")

    initials = "".join(word[0] for word in supplier_name.split()[:3]).upper()
    seq_counters[sup_gstin] = seq_counters.get(sup_gstin, 0) + 1
    inv_number = f"INV/26-27/{initials}-{seq_counters[sup_gstin]:03d}"

    start = date(2026, 4, 1)
    inv_date = start + timedelta(days=rng.randint(0, 260))

    n_items = rng.randint(1, 4)
    chosen_catalog = rng.sample(CATALOG, k=n_items)
    items: list[LineItemData] = []
    taxable_total = Decimal("0.00")
    tax_total = Decimal("0.00")

    for desc, hsn, lo, hi, gst_pct in chosen_catalog:
        qty = Decimal(rng.randint(1, 15))
        # Use occasional .50 paise to exercise round_off realistically
        paise = Decimal("0.50") if rng.random() < 0.25 else Decimal("0.00")
        unit_price = Decimal(rng.randint(lo, hi)) + paise
        taxable_amt = q2(qty * unit_price)
        gst_rate = Decimal(gst_pct)
        item_tax = q2(taxable_amt * gst_rate / Decimal("100"))
        line_total = q2(taxable_amt + item_tax)
        taxable_total += taxable_amt
        tax_total += item_tax
        items.append(
            LineItemData(
                description=desc,
                hsn_sac=hsn,
                quantity=qty,
                unit_price=unit_price,
                taxable_amount=taxable_amt,
                gst_rate=gst_rate,
                line_total=line_total,
            )
        )

    taxable_total = q2(taxable_total)
    tax_total = q2(tax_total)

    if sup_state == buy_state:
        cgst = q2(tax_total / Decimal("2"))
        sgst = q2(tax_total - cgst)
        igst = Decimal("0.00")
    else:
        cgst = Decimal("0.00")
        sgst = Decimal("0.00")
        igst = tax_total

    raw_total = taxable_total + cgst + sgst + igst
    rounded_total = raw_total.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    round_off = q2(rounded_total - raw_total)
    total_amount = q2(raw_total + round_off)

    pos_name = STATES[buy_state][0]
    return InvoiceData(
        id=inv_id,
        file_type=file_type,
        relative_path=relative_path,
        supplier_name=supplier_name,
        supplier_address=make_address(sup_state, rng),
        supplier_gstin=sup_gstin,
        supplier_state_code=sup_state,
        buyer_name=buyer_name,
        buyer_address=make_address(buy_state, rng),
        buyer_gstin=buy_gstin,
        buyer_state_code=buy_state,
        invoice_number=inv_number,
        invoice_date=inv_date.isoformat(),
        place_of_supply_code=buy_state,
        place_of_supply=f"{buy_state}-{pos_name}",
        line_items=items,
        taxable_value=taxable_total,
        cgst_amount=cgst,
        sgst_amount=sgst,
        igst_amount=igst,
        round_off=round_off,
        total_amount=total_amount,
        planted_errors=[],
    )


def apply_error(inv: InvoiceData, error_code: str, rng: random.Random) -> None:
    inv.planted_errors = [error_code]
    if error_code == "GSTIN_CHECKSUM":
        bad_gstin, detail = corrupt_gstin_checksum(inv.supplier_gstin, rng)
        inv.supplier_gstin = bad_gstin
        inv.error_details = detail
    elif error_code == "TAX_SPLIT":
        total_tax = q2(inv.cgst_amount + inv.sgst_amount + inv.igst_amount)
        if inv.supplier_state_code == inv.place_of_supply_code:
            # Intra-state invoice wrongly charged IGST instead of CGST + SGST
            inv.cgst_amount = Decimal("0.00")
            inv.sgst_amount = Decimal("0.00")
            inv.igst_amount = total_tax
            inv.error_details = "Intra-state supply charged IGST instead of CGST+SGST"
        else:
            # Inter-state invoice wrongly charged CGST + SGST instead of IGST
            half = q2(total_tax / Decimal("2"))
            inv.cgst_amount = half
            inv.sgst_amount = q2(total_tax - half)
            inv.igst_amount = Decimal("0.00")
            inv.error_details = "Inter-state supply charged CGST+SGST instead of IGST"
    elif error_code == "WRONG_TOTAL":
        delta = Decimal(rng.choice([-250, -150, -100, 100, 150, 200, 250, 420, 500]))
        orig = inv.total_amount
        inv.total_amount = q2(orig + delta)
        inv.error_details = f"Altered total_amount from {fmt_dec(orig)} to {fmt_dec(inv.total_amount)} (delta {delta:+.0f})"
    elif error_code == "POS_MISMATCH":
        # Base invoice is guaranteed inter-state (supplier_state != buyer_state)
        wrong_pos = inv.supplier_state_code
        orig_pos = inv.place_of_supply
        inv.place_of_supply_code = wrong_pos
        inv.place_of_supply = f"{wrong_pos}-{STATES[wrong_pos][0]}"
        inv.error_details = (
            f"Place of Supply set to {inv.place_of_supply} instead of buyer state {orig_pos}"
        )
    else:
        raise ValueError(f"Unsupported error code for mutation: {error_code}")


def render_pdf(inv: InvoiceData, out_path: Path) -> None:
    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleStyle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        textColor=colors.HexColor("#1E3A5F"),
        spaceAfter=4,
    )
    normal = ParagraphStyle(
        "NormalCompact",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
    )
    bold = ParagraphStyle(
        "BoldCompact",
        parent=normal,
        fontName="Helvetica-Bold",
    )
    small = ParagraphStyle(
        "SmallCompact",
        parent=normal,
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#4B5563"),
    )

    story: list[Any] = []

    header_table = Table(
        [
            [
                Paragraph("TAX INVOICE", title_style),
                Paragraph(
                    f"<b>Invoice No:</b> {inv.invoice_number}<br/>"
                    f"<b>Invoice Date:</b> {inv.invoice_date}<br/>"
                    f"<b>Place of Supply:</b> {inv.place_of_supply}",
                    normal,
                ),
            ]
        ],
        colWidths=[92 * mm, 86 * mm],
    )
    header_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, 0), 1.5, colors.HexColor("#1E3A5F")),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 8),
            ]
        )
    )
    story.append(header_table)
    story.append(Spacer(1, 10))

    party_table = Table(
        [
            [
                Paragraph("<b>SUPPLIER (FROM)</b>", bold),
                Paragraph("<b>BILL TO (BUYER)</b>", bold),
            ],
            [
                Paragraph(
                    f"<b>{inv.supplier_name}</b><br/>"
                    f"{inv.supplier_address}<br/>"
                    f"<b>GSTIN:</b> {inv.supplier_gstin}<br/>"
                    f"<b>State Code:</b> {inv.supplier_state_code}",
                    normal,
                ),
                Paragraph(
                    f"<b>{inv.buyer_name}</b><br/>"
                    f"{inv.buyer_address}<br/>"
                    f"<b>GSTIN:</b> {inv.buyer_gstin}<br/>"
                    f"<b>State Code:</b> {inv.buyer_state_code}",
                    normal,
                ),
            ],
        ],
        colWidths=[89 * mm, 89 * mm],
    )
    party_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F1F5F9")),
                ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(party_table)
    story.append(Spacer(1, 12))

    item_rows: list[list[Any]] = [
        ["#", "Description", "HSN/SAC", "Qty", "Rate (Rs.)", "Taxable (Rs.)", "GST %", "Total (Rs.)"]
    ]
    for idx, item in enumerate(inv.line_items, start=1):
        item_rows.append(
            [
                str(idx),
                Paragraph(item.description, normal),
                item.hsn_sac,
                fmt_dec(item.quantity),
                fmt_inr(item.unit_price),
                fmt_inr(item.taxable_amount),
                f"{int(item.gst_rate)}%",
                fmt_inr(item.line_total),
            ]
        )

    item_table = Table(
        item_rows,
        colWidths=[8 * mm, 55 * mm, 18 * mm, 14 * mm, 22 * mm, 24 * mm, 13 * mm, 24 * mm],
    )
    item_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8.5),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 1), (-1, -1), 8.5),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (2, 0), (2, -1), "CENTER"),
                ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
                ("ALIGN", (6, 0), (6, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(item_table)
    story.append(Spacer(1, 14))

    summary_rows = [
        ["Taxable Value", f"Rs. {fmt_inr(inv.taxable_value)}"],
        ["CGST", f"Rs. {fmt_inr(inv.cgst_amount)}"],
        ["SGST", f"Rs. {fmt_inr(inv.sgst_amount)}"],
        ["IGST", f"Rs. {fmt_inr(inv.igst_amount)}"],
        ["Round Off", f"Rs. {fmt_inr(inv.round_off)}"],
        ["Total Amount", f"Rs. {fmt_inr(inv.total_amount)}"],
    ]
    summary_table = Table(summary_rows, colWidths=[45 * mm, 35 * mm])
    summary_table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -2), "Helvetica"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -2), 9),
                ("FONTSIZE", (0, -1), (-1, -1), 10.5),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#E2E8F0")),
                ("TEXTCOLOR", (0, -1), (-1, -1), colors.HexColor("#0F172A")),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("BOX", (0, 0), (-1, -1), 0.9, colors.HexColor("#64748B")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )

    footer_wrapper = Table(
        [
            [
                Paragraph(
                    "<b>Terms &amp; Declaration:</b><br/>"
                    "We declare that this invoice shows the actual price of the goods/services "
                    "described and that all particulars are true and correct.<br/><br/>"
                    "<i>This is a computer-generated GST tax invoice.</i>",
                    small,
                ),
                summary_table,
            ]
        ],
        colWidths=[98 * mm, 80 * mm],
    )
    footer_wrapper.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("RIGHTPADDING", (1, 0), (1, 0), 0),
                ("LEFTPADDING", (0, 0), (0, 0), 0),
            ]
        )
    )
    story.append(footer_wrapper)
    story.append(Spacer(1, 24))
    story.append(
        Paragraph(
            f"For <b>{inv.supplier_name}</b> &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; Authorised Signatory",
            ParagraphStyle("Sig", parent=normal, alignment=2),
        )
    )

    doc.build(story)


def _find_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        p = Path(path)
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for word in words:
        trial = word if not cur else f"{cur} {word}"
        if draw.textlength(trial, font=font) <= max_width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def render_image(inv: InvoiceData, out_path: Path, rng: random.Random) -> dict[str, float | bool]:
    width, height = 1240, 1754
    paper_color = (
        rng.randint(245, 252),
        rng.randint(243, 250),
        rng.randint(237, 247),
    )
    img = Image.new("RGB", (width, height), paper_color)
    draw = ImageDraw.Draw(img)

    reg_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    ]
    bold_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    ]
    font_title = _find_font(bold_paths, 38)
    font_bold = _find_font(bold_paths, 21)
    font_reg = _find_font(reg_paths, 20)
    font_sm = _find_font(reg_paths, 17)
    font_sm_bold = _find_font(bold_paths, 17)

    ink = (25, 30, 38)
    accent = (30, 58, 95)
    muted = (85, 92, 102)
    border = (145, 155, 170)

    margin_x = 70
    right_x = width - margin_x
    y = 78

    # Header
    draw.text((margin_x, y), "TAX INVOICE", fill=accent, font=font_title)
    meta_x = 720
    draw.text((meta_x, y - 4), f"Invoice No: {inv.invoice_number}", fill=ink, font=font_reg)
    draw.text((meta_x, y + 26), f"Invoice Date: {inv.invoice_date}", fill=ink, font=font_reg)
    draw.text((meta_x, y + 56), f"Place of Supply: {inv.place_of_supply}", fill=ink, font=font_reg)
    y += 100
    draw.line([(margin_x, y), (right_x, y)], fill=accent, width=4)
    y += 28

    # Supplier & Buyer Box
    mid_x = width // 2
    box_top = y
    box_bot = y + 215
    draw.rectangle([(margin_x, box_top), (right_x, box_bot)], outline=border, width=2)
    draw.rectangle([(margin_x, box_top), (right_x, box_top + 40)], fill=(230, 236, 244), outline=border, width=2)
    draw.line([(mid_x, box_top), (mid_x, box_bot)], fill=border, width=2)

    draw.text((margin_x + 16, box_top + 9), "SUPPLIER (FROM)", fill=ink, font=font_sm_bold)
    draw.text((mid_x + 16, box_top + 9), "BILL TO (BUYER)", fill=ink, font=font_sm_bold)

    sy = box_top + 54
    draw.text((margin_x + 16, sy), inv.supplier_name, fill=ink, font=font_bold)
    sy += 30
    for line in _wrap_text(draw, inv.supplier_address, font_sm, mid_x - margin_x - 36):
        draw.text((margin_x + 16, sy), line, fill=muted, font=font_sm)
        sy += 23
    draw.text((margin_x + 16, box_bot - 60), f"GSTIN: {inv.supplier_gstin}", fill=ink, font=font_reg)
    draw.text((margin_x + 16, box_bot - 31), f"State Code: {inv.supplier_state_code}", fill=muted, font=font_sm)

    by = box_top + 54
    draw.text((mid_x + 16, by), inv.buyer_name, fill=ink, font=font_bold)
    by += 30
    for line in _wrap_text(draw, inv.buyer_address, font_sm, right_x - mid_x - 36):
        draw.text((mid_x + 16, by), line, fill=muted, font=font_sm)
        by += 23
    draw.text((mid_x + 16, box_bot - 60), f"GSTIN: {inv.buyer_gstin}", fill=ink, font=font_reg)
    draw.text((mid_x + 16, box_bot - 31), f"State Code: {inv.buyer_state_code}", fill=muted, font=font_sm)

    y = box_bot + 36

    # Line items table
    cols = [
        ("#", 48, "center"),
        ("Description", 352, "left"),
        ("HSN/SAC", 110, "center"),
        ("Qty", 80, "right"),
        ("Rate", 125, "right"),
        ("Taxable", 140, "right"),
        ("GST", 85, "center"),
        ("Total", 160, "right"),
    ]
    col_x = [margin_x]
    for _, w, _ in cols:
        col_x.append(col_x[-1] + w)

    header_h = 46
    draw.rectangle([(margin_x, y), (right_x, y + header_h)], fill=accent)
    for i, (label, w, align) in enumerate(cols):
        tw = draw.textlength(label, font=font_sm_bold)
        tx = col_x[i] + 10 if align == "left" else (
            col_x[i] + (w - tw) / 2 if align == "center" else col_x[i + 1] - tw - 10
        )
        draw.text((tx, y + 13), label, fill=(255, 255, 255), font=font_sm_bold)
    y += header_h

    for idx, item in enumerate(inv.line_items, start=1):
        desc_lines = _wrap_text(draw, item.description, font_sm, cols[1][1] - 20)
        row_h = max(54, 24 + len(desc_lines) * 24)
        if idx % 2 == 0:
            draw.rectangle([(margin_x, y), (right_x, y + row_h)], fill=(242, 245, 249))
        draw.rectangle([(margin_x, y), (right_x, y + row_h)], outline=border, width=1)
        for cx in col_x[1:-1]:
            draw.line([(cx, y), (cx, y + row_h)], fill=border, width=1)

        values = [
            str(idx),
            desc_lines,
            item.hsn_sac,
            fmt_dec(item.quantity),
            fmt_inr(item.unit_price),
            fmt_inr(item.taxable_amount),
            f"{int(item.gst_rate)}%",
            fmt_inr(item.line_total),
        ]
        for i, val in enumerate(values):
            w = cols[i][1]
            align = cols[i][2]
            if isinstance(val, list):
                ly = y + 14
                for line in val:
                    draw.text((col_x[i] + 10, ly), line, fill=ink, font=font_sm)
                    ly += 24
            else:
                tw = draw.textlength(val, font=font_sm)
                tx = col_x[i] + 10 if align == "left" else (
                    col_x[i] + (w - tw) / 2 if align == "center" else col_x[i + 1] - tw - 10
                )
                draw.text((tx, y + 16), val, fill=ink, font=font_sm)
        y += row_h

    y += 42

    # Summary table on right
    sum_left = 720
    sum_mid = 975
    sum_rows = [
        ("Taxable Value", f"Rs. {fmt_inr(inv.taxable_value)}"),
        ("CGST", f"Rs. {fmt_inr(inv.cgst_amount)}"),
        ("SGST", f"Rs. {fmt_inr(inv.sgst_amount)}"),
        ("IGST", f"Rs. {fmt_inr(inv.igst_amount)}"),
        ("Round Off", f"Rs. {fmt_inr(inv.round_off)}"),
        ("Total Amount", f"Rs. {fmt_inr(inv.total_amount)}"),
    ]
    for idx, (label, amount) in enumerate(sum_rows):
        is_total = idx == len(sum_rows) - 1
        rh = 48 if is_total else 40
        bg = (224, 231, 240) if is_total else paper_color
        draw.rectangle([(sum_left, y), (right_x, y + rh)], fill=bg, outline=border, width=1)
        draw.line([(sum_mid, y), (sum_mid, y + rh)], fill=border, width=1)
        fnt = font_bold if is_total else font_reg
        draw.text((sum_left + 14, y + (rh - 22) // 2), label, fill=ink, font=fnt)
        aw = draw.textlength(amount, font=fnt)
        draw.text((right_x - aw - 14, y + (rh - 22) // 2), amount, fill=ink, font=fnt)
        y += rh

    # Declaration on left
    dec_y = y - 248
    draw.text((margin_x, dec_y), "Declaration:", fill=ink, font=font_sm_bold)
    dec_text = (
        "We declare that this invoice shows the actual price of the goods/services "
        "described and that all particulars are true and correct."
    )
    dy = dec_y + 28
    for line in _wrap_text(draw, dec_text, font_sm, 580):
        draw.text((margin_x, dy), line, fill=muted, font=font_sm)
        dy += 24
    draw.text((margin_x, dy + 22), "Computer-generated GST Tax Invoice.", fill=muted, font=font_sm)

    sig_text = f"For {inv.supplier_name}   |   Authorised Signatory"
    sw = draw.textlength(sig_text, font=font_sm_bold)
    draw.text((right_x - sw, y + 70), sig_text, fill=ink, font=font_sm_bold)

    # Subtle phone-photo effects: sensor noise, slight rotation, optional light blur
    noise_sigma = round(rng.uniform(2.5, 6.5), 2)
    noise = Image.effect_noise((width, height), noise_sigma).convert("RGB")
    img = Image.blend(img, noise, alpha=0.04)

    rotation_deg = round(rng.choice([-1, 1]) * rng.uniform(0.4, 1.8), 2)
    bg_color = (
        rng.randint(215, 232),
        rng.randint(212, 228),
        rng.randint(206, 222),
    )
    img = img.rotate(
        rotation_deg,
        resample=Image.Resampling.BICUBIC,
        expand=False,
        fillcolor=bg_color,
    )

    apply_blur = rng.random() < 0.6
    blur_radius = round(rng.uniform(0.3, 0.65), 2) if apply_blur else 0.0
    if apply_blur:
        img = img.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    img.save(out_path, format="PNG", optimize=True)
    return {
        "rotation_deg": rotation_deg,
        "noise_sigma": noise_sigma,
        "blurred": apply_blur,
        "blur_radius": blur_radius,
    }


def _assign_errors(
    total: int, error_counts: dict[str, int], start_id: int, rng: random.Random
) -> dict[int, str]:
    # Reserve first 25% of each batch as clean so duplicates can safely reference earlier invoices
    eligible_start = start_id + max(5, total // 4)
    eligible_ids = list(range(eligible_start, start_id + total))
    rng.shuffle(eligible_ids)

    assignments: dict[int, str] = {}
    cursor = 0
    for code, count in error_counts.items():
        for _ in range(count):
            assignments[eligible_ids[cursor]] = code
            cursor += 1
    return assignments


def generate_dataset(seed: int = 42) -> list[dict[str, Any]]:
    rng = random.Random(seed)

    # Clean output folders so repeated runs produce exact counts
    for folder in (PDF_DIR, IMG_DIR):
        folder.mkdir(parents=True, exist_ok=True)
        for existing in folder.iterdir():
            if existing.is_file():
                existing.unlink()

    pdf_errors = _assign_errors(TOTAL_PDFS, ERROR_COUNTS_PDF, start_id=1, rng=rng)
    img_errors = _assign_errors(TOTAL_IMAGES, ERROR_COUNTS_IMG, start_id=101, rng=rng)
    error_map = {**pdf_errors, **img_errors}

    seq_counters: dict[str, int] = {}
    invoices: list[InvoiceData] = []
    clean_pool: list[InvoiceData] = []

    for inv_id in range(1, TOTAL_PDFS + TOTAL_IMAGES + 1):
        is_pdf = inv_id <= TOTAL_PDFS
        file_type = "pdf" if is_pdf else "image"
        rel_path = (
            f"pdfs/invoice_{inv_id:03d}.pdf"
            if is_pdf
            else f"images/invoice_{inv_id:03d}.png"
        )
        out_path = SAMPLE_DIR / rel_path
        err_code = error_map.get(inv_id)

        if err_code == "DUPLICATE_INVOICE":
            # Pick an earlier clean invoice (mix cross-format duplicates for images)
            if not is_pdf and rng.random() < 0.5:
                candidates = [c for c in clean_pool if c.file_type == "pdf"]
            else:
                candidates = clean_pool
            orig = rng.choice(candidates)
            inv = InvoiceData(
                id=inv_id,
                file_type=file_type,
                relative_path=rel_path,
                supplier_name=orig.supplier_name,
                supplier_address=orig.supplier_address,
                supplier_gstin=orig.supplier_gstin,
                supplier_state_code=orig.supplier_state_code,
                buyer_name=orig.buyer_name,
                buyer_address=orig.buyer_address,
                buyer_gstin=orig.buyer_gstin,
                buyer_state_code=orig.buyer_state_code,
                invoice_number=orig.invoice_number,
                invoice_date=orig.invoice_date,
                place_of_supply_code=orig.place_of_supply_code,
                place_of_supply=orig.place_of_supply,
                line_items=copy.deepcopy(orig.line_items),
                taxable_value=orig.taxable_value,
                cgst_amount=orig.cgst_amount,
                sgst_amount=orig.sgst_amount,
                igst_amount=orig.igst_amount,
                round_off=orig.round_off,
                total_amount=orig.total_amount,
                planted_errors=["DUPLICATE_INVOICE"],
                error_details=f"Duplicate of {orig.relative_path}",
                duplicate_of=orig.relative_path,
            )
        else:
            force_interstate = True if err_code == "POS_MISMATCH" else None
            inv = build_base_invoice(
                inv_id=inv_id,
                file_type=file_type,
                relative_path=rel_path,
                rng=rng,
                seq_counters=seq_counters,
                force_interstate=force_interstate,
            )
            if err_code is not None:
                apply_error(inv, err_code, rng)
            else:
                clean_pool.append(inv)

        if is_pdf:
            render_pdf(inv, out_path)
        else:
            inv.image_effects = render_image(inv, out_path, rng)

        invoices.append(inv)

    ground_truth = [inv.to_ground_truth() for inv in invoices]
    GROUND_TRUTH_PATH.write_text(json.dumps(ground_truth, indent=2), encoding="utf-8")
    _verify_dataset(invoices)
    return ground_truth


def _verify_dataset(invoices: list[InvoiceData]) -> None:
    pdf_count = sum(1 for inv in invoices if inv.file_type == "pdf")
    img_count = sum(1 for inv in invoices if inv.file_type == "image")
    assert pdf_count == TOTAL_PDFS, f"Expected {TOTAL_PDFS} PDFs, got {pdf_count}"
    assert img_count == TOTAL_IMAGES, f"Expected {TOTAL_IMAGES} PNGs, got {img_count}"

    error_tally: dict[str, int] = {}
    seen_clean_keys: set[tuple[str, str]] = set()
    for inv in invoices:
        if not inv.planted_errors:
            assert is_valid_gstin(inv.supplier_gstin), f"Clean invoice {inv.id} bad supplier GSTIN"
            assert is_valid_gstin(inv.buyer_gstin), f"Clean invoice {inv.id} bad buyer GSTIN"
            assert inv.place_of_supply_code == inv.buyer_state_code, f"Clean invoice {inv.id} POS mismatch"
            computed_total = q2(
                inv.taxable_value
                + inv.cgst_amount
                + inv.sgst_amount
                + inv.igst_amount
                + inv.round_off
            )
            assert computed_total == inv.total_amount, f"Clean invoice {inv.id} total mismatch"
            if inv.supplier_state_code == inv.place_of_supply_code:
                assert inv.igst_amount == Decimal("0.00")
            else:
                assert inv.cgst_amount == Decimal("0.00") and inv.sgst_amount == Decimal("0.00")
            key = (inv.supplier_gstin, inv.invoice_number)
            assert key not in seen_clean_keys, f"Unexpected duplicate key {key}"
            seen_clean_keys.add(key)
        else:
            for code in inv.planted_errors:
                error_tally[code] = error_tally.get(code, 0) + 1
            if "GSTIN_CHECKSUM" in inv.planted_errors:
                assert not is_valid_gstin(inv.supplier_gstin)
            if "POS_MISMATCH" in inv.planted_errors:
                assert inv.place_of_supply_code != inv.buyer_state_code

    expected = {
        k: ERROR_COUNTS_PDF[k] + ERROR_COUNTS_IMG[k] for k in ERROR_COUNTS_PDF
    }
    assert error_tally == expected, f"Expected errors {expected}, got {error_tally}"


def main() -> None:
    gt = generate_dataset(seed=42)
    counts: dict[str, int] = {}
    for entry in gt:
        for err in entry["planted_errors"]:
            counts[err] = counts.get(err, 0) + 1
    pdfs = sum(1 for e in gt if e["file_type"] == "pdf")
    imgs = sum(1 for e in gt if e["file_type"] == "image")
    print(f"Generated {len(gt)} invoices ({pdfs} PDFs, {imgs} PNGs) in {SAMPLE_DIR}")
    print(f"Planted errors ({sum(counts.values())} total): {counts}")
    print(f"Ground truth written to {GROUND_TRUTH_PATH}")


if __name__ == "__main__":
    main()
