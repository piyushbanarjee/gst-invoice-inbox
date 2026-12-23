# Extraction & Validation Accuracy Report

- **Dataset:** 150 synthetic GST invoices (100 PDFs + 50 tilted/noisy PNGs)
- **Pipeline mode:** Deterministic regex/layout parser + PyMuPDF / Tesseract OCR (no LLM)
- **Runtime:** 50.32s

## Field-Level Extraction Accuracy

| Field | PDFs (100) | PNGs (50) | Overall (150) |
| --- | ---: | ---: | ---: |
| `supplier_gstin` | 100/100 (100.0%) | 42/50 (84.0%) | 142/150 (94.7%) |
| `buyer_gstin` | 100/100 (100.0%) | 46/50 (92.0%) | 146/150 (97.3%) |
| `invoice_number` | 100/100 (100.0%) | 49/50 (98.0%) | 149/150 (99.3%) |
| `invoice_date` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `place_of_supply` | 100/100 (100.0%) | 49/50 (98.0%) | 149/150 (99.3%) |
| `taxable_value` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `cgst_amount` | 100/100 (100.0%) | 49/50 (98.0%) | 149/150 (99.3%) |
| `sgst_amount` | 100/100 (100.0%) | 49/50 (98.0%) | 149/150 (99.3%) |
| `igst_amount` | 100/100 (100.0%) | 46/50 (92.0%) | 146/150 (97.3%) |
| `round_off` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `total_amount` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `line_count` | 100/100 (100.0%) | 24/50 (48.0%) | 124/150 (82.7%) |

## Planted-Error Detection Rate

- **Overall detection:** 40/40 (100.0%)
- **Clean invoices with false-positive error flags:** 7/110

| Planted Error | Detected | Expected | Rate |
| --- | ---: | ---: | ---: |
| `GSTIN_CHECKSUM` | 10 | 10 | 100.0% |
| `TAX_SPLIT` | 10 | 10 | 100.0% |
| `WRONG_TOTAL` | 10 | 10 | 100.0% |
| `POS_MISMATCH` | 5 | 5 | 100.0% |
| `DUPLICATE_INVOICE` | 5 | 5 | 100.0% |

## Remaining OCR Failure Summary (PNGs)

32 of 50 PNGs had at least one field mismatch (predominantly `line_count` where rotated/blurred table cells broke single-row regex matching, plus occasional digit/letter confusion in Tesseract OCR). Sample cases:

- `images/invoice_102.png`: `line_count` (exp `2`, got `1`)
- `images/invoice_105.png`: `line_count` (exp `4`, got `3`)
- `images/invoice_106.png`: `igst_amount` (exp `15130.17`, got `15.00`)
- `images/invoice_107.png`: `line_count` (exp `1`, got `0`)
- `images/invoice_108.png`: `supplier_gstin` (exp `27AABCS9012F1ZJ`, got `27AABCS9012F12Z`)
- `images/invoice_109.png`: `line_count` (exp `4`, got `2`)
- `images/invoice_111.png`: `line_count` (exp `2`, got `1`)
- `images/invoice_112.png`: `supplier_gstin` (exp `27AABCS9012F1ZJ`, got `19AAECS7788D1ZU`), `buyer_gstin` (exp `19AAECS7788D1ZU`, got `None`), `line_count` (exp `4`, got `3`)
- `images/invoice_113.png`: `line_count` (exp `2`, got `1`)
- `images/invoice_114.png`: `line_count` (exp `4`, got `1`)
