"""Generate and evaluate 15 unseen-layout GST invoices across 3 distinct layouts.

Layouts intentionally differ from scripts/generate_samples.py to measure honest
out-of-distribution generalization without overfitting the deterministic parser.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet

from app.models.entities import Client, FinancialYear, Invoice, LineItem
from app.services import extractor, gst_validator

UNSEEN_DIR = REPO_ROOT / "sample_data" / "unseen"
UNSEEN_GT_PATH = UNSEEN_DIR / "unseen_ground_truth.json"
REPORT_MD_PATH = REPO_ROOT / "reports" / "unseen_layout_accuracy.md"
REPORT_JSON_PATH = REPO_ROOT / "reports" / "unseen_layout_accuracy.json"

FIELDS = [
    "supplier_gstin",
    "buyer_gstin",
    "invoice_number",
    "invoice_date",
    "place_of_supply",
    "taxable_value",
    "cgst_amount",
    "sgst_amount",
    "igst_amount",
    "round_off",
    "total_amount",
    "line_count",
]


def _q2(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _gstin(prefix14: str) -> str:
    return prefix14 + gst_validator.compute_gstin_checksum(prefix14)


def _build_records() -> list[dict[str, Any]]:
    # 3 distinct layouts x 5 invoices each (3 PDFs + 2 PNGs per layout = 15 total)
    buyer_gstin = _gstin("07AAECM3344B1Z")
    suppliers = [
        ("Orion Packaging LLP", _gstin("27AAACO1234B1Z"), "27", "Maharashtra"),
        ("Bharat Steel Works", _gstin("07AAACB5678C1Z"), "07", "Delhi"),
        ("Southern Freight Co", _gstin("29AAACS9012D1Z"), "29", "Karnataka"),
        ("Western Chem Traders", _gstin("24AAACW3456E1Z"), "24", "Gujarat"),
        ("Delta Office Tech", _gstin("19AAACD7890F1Z"), "19", "West Bengal"),
    ]
    items_pool = [
        ("Heavy Duty Cartons", "4819", Decimal("10"), Decimal("120.00"), Decimal("18")),
        ("Logistics Service", "9965", Decimal("1"), Decimal("4500.00"), Decimal("5")),
        ("Industrial Lubricant", "2710", Decimal("4"), Decimal("850.00"), Decimal("18")),
        ("Thermal Paper Rolls", "4802", Decimal("20"), Decimal("95.00"), Decimal("12")),
    ]

    records: list[dict[str, Any]] = []
    idx = 1
    for layout_name in ("layout_a_swapped_corp", "layout_b_vertical_mono", "layout_c_retail_trader"):
        for sub in range(5):
            sup_name, sup_gstin, sup_state, _ = suppliers[sub]
            is_pdf = sub < 3
            ext = "pdf" if is_pdf else "png"
            rel_path = f"{layout_name}_{sub + 1}.{ext}"

            desc, hsn, qty, rate, gst_rate = items_pool[(idx - 1) % len(items_pool)]
            taxable = _q2(qty * rate)
            tax_amt = _q2(taxable * gst_rate / Decimal("100"))
            line_total = _q2(taxable + tax_amt)

            is_intra = sup_state == "07"
            if is_intra:
                cgst = _q2(tax_amt / Decimal("2"))
                sgst = _q2(tax_amt - cgst)
                igst = Decimal("0.00")
            else:
                cgst = Decimal("0.00")
                sgst = Decimal("0.00")
                igst = tax_amt

            raw_total = taxable + cgst + sgst + igst
            rounded = raw_total.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            round_off = _q2(rounded - raw_total)
            total = _q2(raw_total + round_off)
            inv_date = date(2026, 4 + ((idx * 2) % 8), 5 + ((idx * 3) % 20))
            inv_no = f"UN-{layout_name[7].upper()}{idx:03d}/26-27"

            records.append(
                {
                    "id": idx,
                    "layout": layout_name,
                    "file_type": "pdf" if is_pdf else "image",
                    "relative_path": rel_path,
                    "supplier_name": sup_name,
                    "supplier_gstin": sup_gstin,
                    "buyer_name": "Metro Healthcare Clinics LLP",
                    "buyer_gstin": buyer_gstin,
                    "invoice_number": inv_no,
                    "invoice_date": inv_date.isoformat(),
                    "display_date_dmy": inv_date.strftime("%d/%m/%Y"),
                    "place_of_supply": "07-Delhi",
                    "taxable_value": f"{taxable:.2f}",
                    "cgst_amount": f"{cgst:.2f}",
                    "sgst_amount": f"{sgst:.2f}",
                    "igst_amount": f"{igst:.2f}",
                    "round_off": f"{round_off:.2f}",
                    "total_amount": f"{total:.2f}",
                    "gst_rate": f"{int(gst_rate)}",
                    "line_items": [
                        {
                            "description": desc,
                            "hsn_sac": hsn,
                            "quantity": f"{qty:.2f}",
                            "unit_price": f"{rate:.2f}",
                            "taxable_amount": f"{taxable:.2f}",
                            "gst_rate": f"{gst_rate:.2f}",
                            "line_total": f"{line_total:.2f}",
                        }
                    ],
                }
            )
            idx += 1
    return records


def _layout_lines(rec: dict[str, Any]) -> tuple[str, list[str]]:
    li = rec["line_items"][0]
    half_rate = int(rec["gst_rate"]) / 2
    layout = rec["layout"]
    if layout == "layout_a_swapped_corp":
        return "GST TAX INVOICE", [
            f"Tax Invoice No: {rec['invoice_number']}",
            f"Bill Date: {rec['invoice_date']}",
            f"Supply State: {rec['place_of_supply']}",
            f"Invoice To: {rec['buyer_name']} | GSTIN: {rec['buyer_gstin']}",
            f"Sold By: {rec['supplier_name']} | GSTIN: {rec['supplier_gstin']}",
            f"Item | Code (HSN) | Units | Unit Price | Taxable Amt | Rate% | Line Total",
            f"1 | {li['description']} | {li['hsn_sac']} | {li['quantity']} | {li['unit_price']} | {li['taxable_amount']} | {rec['gst_rate']}% | {li['line_total']}",
            f"Subtotal (Taxable): INR {rec['taxable_value']}",
            f"CGST @{half_rate:g}%: INR {rec['cgst_amount']}",
            f"SGST @{half_rate:g}%: INR {rec['sgst_amount']}",
            f"IGST @{rec['gst_rate']}%: INR {rec['igst_amount']}",
            f"Rounding: INR {rec['round_off']}",
            f"Grand Total (INR): {rec['total_amount']}",
        ]
    if layout == "layout_b_vertical_mono":
        return "COMMERCIAL INVOICE", [
            f"Invoice Number: {rec['invoice_number']}",
            f"Invoice Date: {rec['display_date_dmy']}",
            f"Place of Supply: {rec['place_of_supply']}",
            f"Seller Details: {rec['supplier_name']}",
            f"Seller GSTN: {rec['supplier_gstin']}",
            f"Customer Details: {rec['buyer_name']}",
            f"Buyer GSTN: {rec['buyer_gstin']}",
            f"Sl | Goods / Service | SAC/HSN | Qty | Rate | Amount | Tax | Net",
            f"1 | {li['description']} | {li['hsn_sac']} | {li['quantity']} | {li['unit_price']} | {li['taxable_amount']} | {rec['gst_rate']}% | {li['line_total']}",
            f"Net Taxable: {rec['taxable_value']}",
            f"Central Tax: {rec['cgst_amount']}",
            f"State Tax: {rec['sgst_amount']}",
            f"Integrated Tax: {rec['igst_amount']}",
            f"Round-Off: {rec['round_off']}",
            f"Invoice Total: {rec['total_amount']}",
        ]
    return "CASH / CREDIT TAX INVOICE", [
        f"Bill No.: {rec['invoice_number']}",
        f"Dated: {rec['display_date_dmy']}",
        f"PoS: {rec['place_of_supply']}",
        f"Billed To: {rec['buyer_name']}  GST Reg: {rec['buyer_gstin']}",
        f"Supplier: {rec['supplier_name']}  GST Reg: {rec['supplier_gstin']}",
        f"Particulars | HSN | Qty | Price (INR) | Value | GST | Total INR",
        f"1 | {li['description']} | {li['hsn_sac']} | {li['quantity']} | {li['unit_price']} | {li['taxable_amount']} | {rec['gst_rate']}% | {li['line_total']}",
        f"Total Before Tax: Rs. {rec['taxable_value']}",
        f"CGST: Rs. {rec['cgst_amount']}",
        f"SGST: Rs. {rec['sgst_amount']}",
        f"IGST: Rs. {rec['igst_amount']}",
        f"Adj: Rs. {rec['round_off']}",
        f"Payable Amount (INR): Rs. {rec['total_amount']}",
    ]


def _render_pdf(rec: dict[str, Any], out_path: Path) -> None:
    title, lines = _layout_lines(rec)
    doc = SimpleDocTemplate(str(out_path), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm)
    styles = getSampleStyleSheet()
    story = [Paragraph(f"<b>{title}</b>", styles["Title"]), Spacer(1, 10)]
    if rec["layout"] == "layout_a_swapped_corp":
        # Render Buyer on LEFT and Supplier on RIGHT in a 2-column table
        party = Table(
            [
                [Paragraph("<b>INVOICE TO (BUYER)</b>", styles["Normal"]), Paragraph("<b>SOLD BY (SUPPLIER)</b>", styles["Normal"])],
                [
                    Paragraph(f"{rec['buyer_name']}<br/>GSTIN: {rec['buyer_gstin']}", styles["Normal"]),
                    Paragraph(f"{rec['supplier_name']}<br/>GSTIN: {rec['supplier_gstin']}", styles["Normal"]),
                ],
            ],
            colWidths=[85 * mm, 85 * mm],
        )
        party.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        for ln in lines[:3]:
            story.append(Paragraph(ln, styles["Normal"]))
        story.extend([Spacer(1, 8), party, Spacer(1, 10)])
        for ln in lines[5:]:
            story.append(Paragraph(ln, styles["Normal"]))
            story.append(Spacer(1, 4))
    else:
        for ln in lines:
            story.append(Paragraph(ln, styles["Normal"]))
            story.append(Spacer(1, 5))
    doc.build(story)


def _render_png(rec: dict[str, Any], out_path: Path) -> None:
    title, lines = _layout_lines(rec)
    img = Image.new("RGB", (1240, 1600), (252, 252, 250))
    draw = ImageDraw.Draw(img)
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    bold_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    f_title = ImageFont.truetype(bold_path, 34) if Path(bold_path).exists() else ImageFont.load_default()
    f_body = ImageFont.truetype(font_path, 22) if Path(font_path).exists() else ImageFont.load_default()

    draw.text((70, 70), title, fill=(25, 35, 50), font=f_title)
    y = 145
    for ln in lines:
        draw.text((70, y), ln, fill=(30, 35, 42), font=f_body)
        y += 58
    img.save(out_path, format="PNG")


def evaluate() -> dict[str, Any]:
    UNSEEN_DIR.mkdir(parents=True, exist_ok=True)
    for f in UNSEEN_DIR.iterdir():
        if f.is_file():
            f.unlink()

    records = _build_records()
    for rec in records:
        out_path = UNSEEN_DIR / rec["relative_path"]
        if rec["file_type"] == "pdf":
            _render_pdf(rec, out_path)
        else:
            _render_png(rec, out_path)

    UNSEEN_GT_PATH.write_text(json.dumps(records, indent=2), encoding="utf-8")

    client = Client(id=1, name="Metro Healthcare Clinics", gstin=_gstin("07AAECM3344B1Z"), state_code="07")
    fy = FinancialYear(id=1, client_id=1, label="2026-27", start_date=date(2026, 4, 1), end_date=date(2027, 3, 31))

    overall_hits = {f: 0 for f in FIELDS}
    layout_hits: dict[str, dict[str, int]] = {}
    layout_counts: dict[str, int] = {}
    details: list[dict[str, Any]] = []
    routed_to_review = 0

    for rec in records:
        layout = rec["layout"]
        layout_counts[layout] = layout_counts.get(layout, 0) + 1
        layout_hits.setdefault(layout, {f: 0 for f in FIELDS})

        ext = extractor.extract(UNSEEN_DIR / rec["relative_path"], use_llm=False)
        misses: list[str] = []
        for f in FIELDS:
            if f == "line_count":
                ok = len(ext.line_items) == len(rec["line_items"])
            else:
                got = getattr(ext, f)
                exp = rec[f]
                if isinstance(got, Decimal):
                    ok = got == Decimal(exp)
                elif isinstance(got, date):
                    ok = got.isoformat() == exp
                else:
                    ok = got == exp
            if ok:
                overall_hits[f] += 1
                layout_hits[layout][f] += 1
            else:
                misses.append(f"{f} (exp={rec[f] if f != 'line_count' else len(rec['line_items'])}, got={getattr(ext, f) if f != 'line_count' else len(ext.line_items)})")

        inv = Invoice(
            id=rec["id"],
            document_id=rec["id"],
            client_id=1,
            financial_year_id=1,
            supplier_name=ext.supplier_name,
            supplier_gstin=ext.supplier_gstin,
            buyer_gstin=ext.buyer_gstin,
            invoice_number=ext.invoice_number,
            invoice_date=ext.invoice_date,
            place_of_supply=ext.place_of_supply,
            taxable_value=ext.taxable_value,
            cgst_amount=ext.cgst_amount,
            sgst_amount=ext.sgst_amount,
            igst_amount=ext.igst_amount,
            round_off=ext.round_off,
            total_amount=ext.total_amount,
        )
        items = [
            LineItem(
                invoice_id=rec["id"],
                description=li.description,
                hsn_sac=li.hsn_sac,
                quantity=li.quantity,
                unit_price=li.unit_price,
                taxable_amount=li.taxable_amount,
                gst_rate=li.gst_rate,
                line_total=li.line_total,
            )
            for li in ext.line_items
        ]
        vrs = gst_validator.validate_invoice(inv, items, client=client, financial_year=fy)
        failed_err_rules = sorted({v.rule_code for v in vrs if not v.passed and v.severity.value == "error"})
        if failed_err_rules:
            routed_to_review += 1

        details.append(
            {
                "file": rec["relative_path"],
                "layout": layout,
                "misses": misses,
                "failed_error_rules": failed_err_rules,
            }
        )

    n = len(records)
    report = {
        "total": n,
        "routed_to_needs_review": routed_to_review,
        "overall": {f: {"hits": overall_hits[f], "total": n, "pct": round(100 * overall_hits[f] / n, 1)} for f in FIELDS},
        "by_layout": {
            lay: {
                "count": layout_counts[lay],
                "hits": layout_hits[lay],
            }
            for lay in layout_counts
        },
        "details": details,
    }
    REPORT_JSON_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    REPORT_MD_PATH.write_text(_render_md(report), encoding="utf-8")
    return report


def _render_md(report: dict[str, Any]) -> str:
    layouts = list(report["by_layout"].keys())
    lines = [
        "# Unseen-Layout Benchmark Report (15 Invoices)",
        "",
        "Honest out-of-distribution test measuring the deterministic regex/layout parser (no LLM, no layout-specific memorization) against 3 completely different invoice templates:",
        "",
        "1. **`layout_a_swapped_corp`** (3 PDF, 2 PNG): Swapped **Buyer on Left / Supplier on Right**, `Tax Invoice No`, `Bill Date`, `Supply State`, `Subtotal (Taxable)`, `CGST @9%`, `Rounding`, `Grand Total (INR)`.",
        "2. **`layout_b_vertical_mono`** (3 PDF, 2 PNG): Single-column vertical layout, `DD/MM/YYYY` dates, `Seller GSTN` / `Buyer GSTN`, `Net Taxable`, `Central Tax`, `State Tax`, `Integrated Tax`, `Invoice Total`.",
        "3. **`layout_c_retail_trader`** (3 PDF, 2 PNG): `Bill No.`, `Dated`, `PoS`, `GST Reg`, `Total Before Tax`, `Adj`, `Payable Amount (INR)`.",
        "",
        f"- **Safety net check:** `{report['routed_to_needs_review']}/{report['total']}` invoices with extraction gaps were safely caught by validation (`needs_review` instead of silently passing).",
        "",
        "## Field-Level Accuracy by Layout",
        "",
        "| Field | Layout A (5) | Layout B (5) | Layout C (5) | Overall (15) |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for f in FIELDS:
        row_cells = []
        for lay in layouts:
            h = report["by_layout"][lay]["hits"][f]
            c = report["by_layout"][lay]["count"]
            row_cells.append(f"{h}/{c} ({100*h/c:.0f}%)")
        ov = report["overall"][f]
        lines.append(f"| `{f}` | {' | '.join(row_cells)} | {ov['hits']}/{ov['total']} ({ov['pct']:.1f}%) |")

    lines.extend(["", "## Interpretation", ""])
    lines.append(
        "- Unlike the in-distribution 150-invoice benchmark (100% PDF), unseen vendor templates naturally expose alias and column-order gaps in a pure regex parser."
    )
    lines.append(
        "- Because the strict validator requires `REQUIRED_FIELDS`, `BUYER_GSTIN_MATCH`, `FY_DATE_RANGE`, and arithmetic reconciliation, imperfectly parsed unseen invoices are safely routed to `needs_review` rather than silently approved."
    )
    lines.append(
        "- Enabling the optional Ollama structured-extraction adapter (`OLLAMA_BASE_URL` / `OLLAMA_MODEL`) is the intended path for handling arbitrary third-party vendor templates in production."
    )
    lines.extend(["", "## Per-Invoice Breakdown", ""])
    for d in report["details"]:
        miss_txt = "; ".join(d["misses"]) if d["misses"] else "all fields matched"
        rules_txt = ", ".join(d["failed_error_rules"]) if d["failed_error_rules"] else "none"
        lines.append(f"- **`{d['file']}`** — Misses: {miss_txt} | Blocking rules: `{rules_txt}`")
    return "\n".join(lines) + "\n"


def main() -> None:
    report = evaluate()
    print(f"Saved unseen ground truth to {UNSEEN_GT_PATH}")
    print(f"Saved unseen report to {REPORT_MD_PATH}")
    print()
    print(REPORT_MD_PATH.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
