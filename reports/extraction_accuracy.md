# Extraction & Validation Accuracy Report

- **Dataset:** 150 synthetic GST invoices (100 PDFs + 50 tilted/noisy PNGs)
- **Pipeline mode:** Deterministic regex/layout parser + PyMuPDF / Tesseract OCR (no LLM)
- **Runtime:** 48.24s

## Field-Level Extraction Accuracy

| Field | PDFs (100) | PNGs (50) | Overall (150) |
| --- | ---: | ---: | ---: |
| `supplier_name` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `supplier_gstin` | 100/100 (100.0%) | 41/50 (82.0%) | 141/150 (94.0%) |
| `buyer_gstin` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `invoice_number` | 100/100 (100.0%) | 49/50 (98.0%) | 149/150 (99.3%) |
| `invoice_date` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `place_of_supply` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `taxable_value` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `cgst_amount` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `sgst_amount` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `igst_amount` | 100/100 (100.0%) | 48/50 (96.0%) | 148/150 (98.7%) |
| `round_off` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `total_amount` | 100/100 (100.0%) | 50/50 (100.0%) | 150/150 (100.0%) |
| `line_count` | 100/100 (100.0%) | 45/50 (90.0%) | 145/150 (96.7%) |

## Planted-Error Detection Rate

- **Overall detection:** 40/40 (100.0%)
- **Clean invoices with false-positive error flags:** 10/110 (`{'GRAND_TOTAL': 1, 'GSTIN_CHECKSUM': 8, 'GSTIN_FORMAT': 8, 'LINE_TO_HEADER_TAX': 1}`)

| Planted Error | Detected | Expected | Rate |
| --- | ---: | ---: | ---: |
| `GSTIN_CHECKSUM` | 10 | 10 | 100.0% |
| `TAX_SPLIT` | 10 | 10 | 100.0% |
| `WRONG_TOTAL` | 10 | 10 | 100.0% |
| `POS_MISMATCH` | 5 | 5 | 100.0% |
| `DUPLICATE_INVOICE` | 5 | 5 | 100.0% |

## Remaining OCR Failure Summary (PNGs)

15 of 50 PNGs had at least one field mismatch (predominantly `line_count` where rotated/blurred table cells broke single-row regex matching, plus occasional digit/letter confusion in Tesseract OCR). Sample cases:

- `images/invoice_102.png`: `supplier_gstin` (exp `07AABCY2345J1Z8`, got `07AABCY2345)1Z8`)
- `images/invoice_106.png`: `line_count` (exp `1`, got `0`)
- `images/invoice_108.png`: `supplier_gstin` (exp `27AABCS9012F1ZJ`, got `27AABCS9012F1Z)`)
- `images/invoice_112.png`: `supplier_gstin` (exp `27AABCS9012F1ZJ`, got `27AABCS9012F1Z)`)
- `images/invoice_113.png`: `igst_amount` (exp `12507.84`, got `1507.84`)
- `images/invoice_118.png`: `line_count` (exp `3`, got `2`)
- `images/invoice_119.png`: `supplier_gstin` (exp `27AAACA1234B1ZI`, got `27AAACA1234B12ZI`)
- `images/invoice_120.png`: `supplier_gstin` (exp `27AAACA1234B1ZI`, got `27AAACA1234B12ZI`), `invoice_number` (exp `INV/26-27/AIS-008`, got `INV/26-27/AlS-008`)
- `images/invoice_121.png`: `supplier_gstin` (exp `27AABCS9012F1ZJ`, got `27AABCS9012F1Z)`)
- `images/invoice_127.png`: `igst_amount` (exp `6699.42`, got `7.00`), `line_count` (exp `1`, got `0`)
