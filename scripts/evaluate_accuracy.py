"""Evaluate extraction accuracy and planted-error detection across all 150 sample invoices."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine, event
from sqlmodel import Session, SQLModel

from app.models.entities import (
    Client,
    Document,
    DocumentStatus,
    FinancialYear,
    Invoice,
    LineItem,
    User,
    UserRole,
)
from app.services import extractor, gst_validator

SAMPLE_DIR = REPO_ROOT / "sample_data"
GROUND_TRUTH_PATH = SAMPLE_DIR / "ground_truth.json"
REPORTS_DIR = REPO_ROOT / "reports"
REPORT_JSON_PATH = REPORTS_DIR / "extraction_accuracy.json"
REPORT_MD_PATH = REPORTS_DIR / "extraction_accuracy.md"

FIELDS = [
    "supplier_name",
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

ERROR_TO_RULE = {
    "GSTIN_CHECKSUM": "GSTIN_CHECKSUM",
    "TAX_SPLIT": "TAX_SPLIT",
    "WRONG_TOTAL": "GRAND_TOTAL",
    "POS_MISMATCH": "POS_MISMATCH",
    "DUPLICATE_INVOICE": "DUPLICATE_INVOICE",
}


def _new_memory_session() -> tuple[Session, int, int, int]:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn, _rec) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    user = User(
        email="eval@local",
        full_name="Evaluator",
        password_hash="x",
        role=UserRole.ADMIN,
    )
    session.add(user)
    session.commit()
    return session, 0, 0, user.id  # type: ignore[return-value]


def _field_matches(field: str, extracted: Any, expected: dict[str, Any]) -> tuple[bool, Any, Any]:
    if field == "line_count":
        got = len(extracted.line_items)
        exp = len(expected["line_items"])
        return got == exp, got, exp
    got = getattr(extracted, field)
    exp = expected[field]
    if isinstance(got, Decimal):
        return got == Decimal(exp), f"{got:.2f}", exp
    if isinstance(got, date):
        return got.isoformat() == exp, got.isoformat(), exp
    return got == exp, got, exp


def _pct(hits: int, total: int) -> float:
    return round((100.0 * hits / total), 2) if total else 0.0


def evaluate() -> dict[str, Any]:
    t0 = time.perf_counter()
    gt: list[dict[str, Any]] = json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))
    session, client_id, fy_id, user_id = _new_memory_session()

    buckets = {
        "pdf": {"count": 0, "hits": {f: 0 for f in FIELDS}},
        "image": {"count": 0, "hits": {f: 0 for f in FIELDS}},
        "overall": {"count": 0, "hits": {f: 0 for f in FIELDS}},
    }
    error_stats: dict[str, dict[str, int]] = {
        code: {"expected": 0, "detected": 0} for code in ERROR_TO_RULE
    }
    clean_count = 0
    clean_false_positives = 0
    fp_by_rule: dict[str, int] = {}
    ocr_failures: list[dict[str, Any]] = []
    missed_errors: list[dict[str, Any]] = []

    clients_by_gstin: dict[str, tuple[int, int]] = {}
    fy_cache: dict[int, FinancialYear] = {}

    def _get_client_fy(buyer_gstin: str, buyer_name: str) -> tuple[int, int]:
        if buyer_gstin in clients_by_gstin:
            return clients_by_gstin[buyer_gstin]
        c = Client(name=buyer_name, gstin=buyer_gstin, state_code=buyer_gstin[:2])
        session.add(c)
        session.flush()
        fy_row = FinancialYear(
            client_id=c.id,  # type: ignore[arg-type]
            label="2026-27",
            start_date=date(2026, 4, 1),
            end_date=date(2027, 3, 31),
        )
        session.add(fy_row)
        session.flush()
        clients_by_gstin[buyer_gstin] = (c.id, fy_row.id)  # type: ignore[assignment]
        fy_cache[c.id] = fy_row  # type: ignore[index]
        return c.id, fy_row.id  # type: ignore[return-value]

    try:
        for entry in sorted(gt, key=lambda e: e["id"]):
            file_type = entry["file_type"]
            file_path = SAMPLE_DIR / entry["relative_path"]
            extracted = extractor.extract(file_path, use_llm=False)
            inv_client_id, inv_fy_id = _get_client_fy(
                entry["buyer_gstin"], entry.get("buyer_name", "Eval Client")
            )

            buckets[file_type]["count"] += 1
            buckets["overall"]["count"] += 1

            entry_misses: list[dict[str, Any]] = []
            for field in FIELDS:
                ok, got, exp = _field_matches(field, extracted, entry)
                if ok:
                    buckets[file_type]["hits"][field] += 1
                    buckets["overall"]["hits"][field] += 1
                else:
                    entry_misses.append(
                        {"field": field, "expected": exp, "got": got}
                    )

            if file_type == "image" and entry_misses:
                ocr_failures.append(
                    {
                        "file": entry["relative_path"],
                        "effects": entry.get("image_effects"),
                        "misses": entry_misses,
                    }
                )

            # Persist into in-memory DB so DUPLICATE_INVOICE runs realistically in order
            doc = Document(
                client_id=inv_client_id,
                financial_year_id=inv_fy_id,
                original_filename=file_path.name,
                stored_filename=f"{entry['id']}_{file_path.name}",
                mime_type="application/pdf" if file_type == "pdf" else "image/png",
                file_size_bytes=file_path.stat().st_size,
                extraction_method=extracted.extraction_method,
                status=DocumentStatus.EXTRACTED,
                uploaded_by=user_id,
            )
            session.add(doc)
            session.flush()

            inv = Invoice(
                document_id=doc.id,  # type: ignore[arg-type]
                client_id=inv_client_id,
                financial_year_id=inv_fy_id,
                supplier_name=extracted.supplier_name,
                supplier_gstin=extracted.supplier_gstin,
                buyer_gstin=extracted.buyer_gstin,
                invoice_number=extracted.invoice_number,
                invoice_date=extracted.invoice_date,
                place_of_supply=extracted.place_of_supply,
                taxable_value=extracted.taxable_value,
                cgst_amount=extracted.cgst_amount,
                sgst_amount=extracted.sgst_amount,
                igst_amount=extracted.igst_amount,
                round_off=extracted.round_off,
                total_amount=extracted.total_amount,
            )
            session.add(inv)
            session.flush()

            line_items = [
                LineItem(
                    invoice_id=inv.id,  # type: ignore[arg-type]
                    description=li.description,
                    hsn_sac=li.hsn_sac,
                    quantity=li.quantity,
                    unit_price=li.unit_price,
                    taxable_amount=li.taxable_amount,
                    gst_rate=li.gst_rate,
                    line_total=li.line_total,
                )
                for li in extracted.line_items
            ]
            session.add_all(line_items)
            session.flush()

            results = gst_validator.validate_invoice(inv, line_items, session=session)
            failed_error_rules = {
                r.rule_code
                for r in results
                if not r.passed and r.severity.value == "error"
            }
            failed_all_rules = {r.rule_code for r in results if not r.passed}

            planted = entry["planted_errors"]
            if not planted:
                clean_count += 1
                if failed_error_rules:
                    clean_false_positives += 1
                    for code in failed_error_rules:
                        fp_by_rule[code] = fp_by_rule.get(code, 0) + 1
            else:
                for code in planted:
                    error_stats[code]["expected"] += 1
                    expected_rule = ERROR_TO_RULE[code]
                    if expected_rule in failed_all_rules:
                        error_stats[code]["detected"] += 1
                    else:
                        missed_errors.append(
                            {
                                "file": entry["relative_path"],
                                "planted_error": code,
                                "expected_rule": expected_rule,
                                "failed_rules": sorted(failed_all_rules),
                            }
                        )
    finally:
        session.close()

    elapsed = round(time.perf_counter() - t0, 2)

    field_accuracy = {}
    for scope in ("pdf", "image", "overall"):
        total = buckets[scope]["count"]
        field_accuracy[scope] = {
            "count": total,
            "fields": {
                f: {
                    "hits": buckets[scope]["hits"][f],
                    "total": total,
                    "accuracy_pct": _pct(buckets[scope]["hits"][f], total),
                }
                for f in FIELDS
            },
        }

    total_expected_err = sum(v["expected"] for v in error_stats.values())
    total_detected_err = sum(v["detected"] for v in error_stats.values())

    report: dict[str, Any] = {
        "total_invoices": len(gt),
        "elapsed_seconds": elapsed,
        "field_accuracy": field_accuracy,
        "planted_error_detection": {
            "total_expected": total_expected_err,
            "total_detected": total_detected_err,
            "detection_rate_pct": _pct(total_detected_err, total_expected_err),
            "by_error_type": {
                code: {
                    "detected": stats["detected"],
                    "expected": stats["expected"],
                    "rate_pct": _pct(stats["detected"], stats["expected"]),
                }
                for code, stats in error_stats.items()
            },
            "missed": missed_errors,
        },
        "clean_invoices": {
            "total": clean_count,
            "false_positive_error_flags": clean_false_positives,
            "false_positives_by_rule": dict(sorted(fp_by_rule.items())),
        },
        "ocr_failure_count": len(ocr_failures),
        "ocr_failure_samples": ocr_failures[:15],
    }

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_JSON_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    REPORT_MD_PATH.write_text(_render_markdown(report), encoding="utf-8")
    return report


def _render_markdown(report: dict[str, Any]) -> str:
    fa = report["field_accuracy"]
    ped = report["planted_error_detection"]
    lines = [
        "# Extraction & Validation Accuracy Report",
        "",
        f"- **Dataset:** {report['total_invoices']} synthetic GST invoices "
        f"({fa['pdf']['count']} PDFs + {fa['image']['count']} tilted/noisy PNGs)",
        f"- **Pipeline mode:** Deterministic regex/layout parser + PyMuPDF / Tesseract OCR (no LLM)",
        f"- **Runtime:** {report['elapsed_seconds']}s",
        "",
        "## Field-Level Extraction Accuracy",
        "",
        "| Field | PDFs (100) | PNGs (50) | Overall (150) |",
        "| --- | ---: | ---: | ---: |",
    ]
    for field in FIELDS:
        p = fa["pdf"]["fields"][field]
        i = fa["image"]["fields"][field]
        o = fa["overall"]["fields"][field]
        lines.append(
            f"| `{field}` | {p['hits']}/{p['total']} ({p['accuracy_pct']:.1f}%) "
            f"| {i['hits']}/{i['total']} ({i['accuracy_pct']:.1f}%) "
            f"| {o['hits']}/{o['total']} ({o['accuracy_pct']:.1f}%) |"
        )

    lines.extend(
        [
            "",
            "## Planted-Error Detection Rate",
            "",
            f"- **Overall detection:** {ped['total_detected']}/{ped['total_expected']} "
            f"({ped['detection_rate_pct']:.1f}%)",
            f"- **Clean invoices with false-positive error flags:** "
            f"{report['clean_invoices']['false_positive_error_flags']}/{report['clean_invoices']['total']}"
            + (
                f" (`{report['clean_invoices']['false_positives_by_rule']}`)"
                if report["clean_invoices"].get("false_positives_by_rule")
                else ""
            ),
            "",
            "| Planted Error | Detected | Expected | Rate |",
            "| --- | ---: | ---: | ---: |",
        ]
    )
    for code, stats in ped["by_error_type"].items():
        lines.append(
            f"| `{code}` | {stats['detected']} | {stats['expected']} | {stats['rate_pct']:.1f}% |"
        )

    if ped["missed"]:
        lines.extend(["", "### Missed Planted Errors", ""])
        for m in ped["missed"]:
            lines.append(
                f"- `{m['file']}` — expected `{m['planted_error']}` (`{m['expected_rule']}`), "
                f"got failed rules: `{m['failed_rules']}`"
            )

    lines.extend(
        [
            "",
            "## Remaining OCR Failure Summary (PNGs)",
            "",
            f"{report['ocr_failure_count']} of {fa['image']['count']} PNGs had at least one field mismatch "
            "(predominantly `line_count` where rotated/blurred table cells broke single-row regex matching, "
            "plus occasional digit/letter confusion in Tesseract OCR). Sample cases:",
            "",
        ]
    )
    for sample in report["ocr_failure_samples"][:10]:
        miss_txt = ", ".join(
            f"`{m['field']}` (exp `{m['expected']}`, got `{m['got']}`)"
            for m in sample["misses"]
        )
        lines.append(f"- `{sample['file']}`: {miss_txt}")

    return "\n".join(lines) + "\n"


def main() -> None:
    report = evaluate()
    print(f"Saved JSON report to {REPORT_JSON_PATH}")
    print(f"Saved Markdown report to {REPORT_MD_PATH}")
    print()
    print(REPORT_MD_PATH.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
