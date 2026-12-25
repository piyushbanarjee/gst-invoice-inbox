# Unseen-Layout Benchmark Report (15 Invoices)

Honest out-of-distribution test measuring the deterministic regex/layout parser (no LLM, no layout-specific memorization) against 3 completely different invoice templates:

1. **`layout_a_swapped_corp`** (3 PDF, 2 PNG): Swapped **Buyer on Left / Supplier on Right**, `Tax Invoice No`, `Bill Date`, `Supply State`, `Subtotal (Taxable)`, `CGST @9%`, `Rounding`, `Grand Total (INR)`.
2. **`layout_b_vertical_mono`** (3 PDF, 2 PNG): Single-column vertical layout, `DD/MM/YYYY` dates, `Seller GSTN` / `Buyer GSTN`, `Net Taxable`, `Central Tax`, `State Tax`, `Integrated Tax`, `Invoice Total`.
3. **`layout_c_retail_trader`** (3 PDF, 2 PNG): `Bill No.`, `Dated`, `PoS`, `GST Reg`, `Total Before Tax`, `Adj`, `Payable Amount (INR)`.

- **Safety net check:** `15/15` invoices with extraction gaps were safely caught by validation (`needs_review` instead of silently passing).

## Field-Level Accuracy by Layout

| Field | Layout A (5) | Layout B (5) | Layout C (5) | Overall (15) |
| --- | ---: | ---: | ---: | ---: |
| `supplier_gstin` | 0/5 (0%) | 5/5 (100%) | 2/5 (40%) | 7/15 (46.7%) |
| `buyer_gstin` | 0/5 (0%) | 5/5 (100%) | 0/5 (0%) | 5/15 (33.3%) |
| `invoice_number` | 5/5 (100%) | 5/5 (100%) | 0/5 (0%) | 10/15 (66.7%) |
| `invoice_date` | 0/5 (0%) | 5/5 (100%) | 0/5 (0%) | 5/15 (33.3%) |
| `place_of_supply` | 0/5 (0%) | 5/5 (100%) | 0/5 (0%) | 5/15 (33.3%) |
| `taxable_value` | 0/5 (0%) | 0/5 (0%) | 0/5 (0%) | 0/15 (0.0%) |
| `cgst_amount` | 5/5 (100%) | 4/5 (80%) | 5/5 (100%) | 14/15 (93.3%) |
| `sgst_amount` | 5/5 (100%) | 4/5 (80%) | 5/5 (100%) | 14/15 (93.3%) |
| `igst_amount` | 5/5 (100%) | 1/5 (20%) | 5/5 (100%) | 11/15 (73.3%) |
| `round_off` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `total_amount` | 0/5 (0%) | 0/5 (0%) | 0/5 (0%) | 0/15 (0.0%) |
| `line_count` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |

## Interpretation

- Unlike the in-distribution 150-invoice benchmark (100% PDF), unseen vendor templates naturally expose alias and column-order gaps in a pure regex parser.
- Because the strict validator requires `REQUIRED_FIELDS`, `BUYER_GSTIN_MATCH`, `FY_DATE_RANGE`, and arithmetic reconciliation, imperfectly parsed unseen invoices are safely routed to `needs_review` rather than silently approved.
- Enabling the optional Ollama structured-extraction adapter (`OLLAMA_BASE_URL` / `OLLAMA_MODEL`) is the intended path for handling arbitrary third-party vendor templates in production.

## Per-Invoice Breakdown

- **`layout_a_swapped_corp_1.pdf`** — Misses: supplier_gstin (exp=27AAACO1234B1Z4, got=07AAECM3344B1ZX); buyer_gstin (exp=07AAECM3344B1ZX, got=27AAACO1234B1Z4); invoice_date (exp=2026-06-08, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=1200.00, got=0.00); total_amount (exp=1416.00, got=0.00) | Blocking rules: `BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
- **`layout_a_swapped_corp_2.pdf`** — Misses: supplier_gstin (exp=07AAACB5678C1ZT, got=07AAECM3344B1ZX); buyer_gstin (exp=07AAECM3344B1ZX, got=07AAACB5678C1ZT); invoice_date (exp=2026-08-11, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=4500.00, got=0.00); total_amount (exp=4725.00, got=0.00) | Blocking rules: `BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
- **`layout_a_swapped_corp_3.pdf`** — Misses: supplier_gstin (exp=29AAACS9012D1ZK, got=07AAECM3344B1ZX); buyer_gstin (exp=07AAECM3344B1ZX, got=29AAACS9012D1ZK); invoice_date (exp=2026-10-14, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=3400.00, got=0.00); total_amount (exp=4012.00, got=0.00) | Blocking rules: `BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
- **`layout_a_swapped_corp_4.png`** — Misses: supplier_gstin (exp=24AAACW3456E1ZK, got=07AAECM3344B1ZX); buyer_gstin (exp=07AAECM3344B1ZX, got=24AAACW3456E1ZK); invoice_date (exp=2026-04-17, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=1900.00, got=0.00); total_amount (exp=2128.00, got=0.00) | Blocking rules: `BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
- **`layout_a_swapped_corp_5.png`** — Misses: supplier_gstin (exp=19AAACD7890F1ZE, got=07AAECM3344B1ZX); buyer_gstin (exp=07AAECM3344B1ZX, got=19AAACD7890F1ZE); invoice_date (exp=2026-06-20, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=1200.00, got=0.00); total_amount (exp=1416.00, got=0.00) | Blocking rules: `BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
- **`layout_b_vertical_mono_1.pdf`** — Misses: taxable_value (exp=4500.00, got=0.00); igst_amount (exp=225.00, got=0.00); total_amount (exp=4725.00, got=0.00) | Blocking rules: `LINE_TO_HEADER_TAX, REQUIRED_FIELDS`
- **`layout_b_vertical_mono_2.pdf`** — Misses: taxable_value (exp=3400.00, got=0.00); cgst_amount (exp=306.00, got=0.00); sgst_amount (exp=306.00, got=0.00); total_amount (exp=4012.00, got=0.00) | Blocking rules: `LINE_TO_HEADER_TAX, REQUIRED_FIELDS`
- **`layout_b_vertical_mono_3.pdf`** — Misses: taxable_value (exp=1900.00, got=0.00); igst_amount (exp=228.00, got=0.00); total_amount (exp=2128.00, got=0.00) | Blocking rules: `LINE_TO_HEADER_TAX, REQUIRED_FIELDS`
- **`layout_b_vertical_mono_4.png`** — Misses: taxable_value (exp=1200.00, got=0.00); igst_amount (exp=216.00, got=0.00); total_amount (exp=1416.00, got=0.00) | Blocking rules: `LINE_TO_HEADER_TAX, REQUIRED_FIELDS`
- **`layout_b_vertical_mono_5.png`** — Misses: taxable_value (exp=4500.00, got=0.00); igst_amount (exp=225.00, got=0.00); total_amount (exp=4725.00, got=0.00) | Blocking rules: `LINE_TO_HEADER_TAX, REQUIRED_FIELDS`
- **`layout_c_retail_trader_1.pdf`** — Misses: supplier_gstin (exp=27AAACO1234B1Z4, got=07AAECM3344B1ZX); buyer_gstin (exp=07AAECM3344B1ZX, got=27AAACO1234B1Z4); invoice_number (exp=UN-C011/26-27, got=None); invoice_date (exp=2026-10-18, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=3400.00, got=0.00); total_amount (exp=4012.00, got=0.00) | Blocking rules: `BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
- **`layout_c_retail_trader_2.pdf`** — Misses: supplier_gstin (exp=07AAACB5678C1ZT, got=07AAECM3344B1ZX); buyer_gstin (exp=07AAECM3344B1ZX, got=07AAACB5678C1ZT); invoice_number (exp=UN-C012/26-27, got=None); invoice_date (exp=2026-04-21, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=1900.00, got=0.00); total_amount (exp=2128.00, got=0.00) | Blocking rules: `BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
- **`layout_c_retail_trader_3.pdf`** — Misses: supplier_gstin (exp=29AAACS9012D1ZK, got=07AAECM3344B1ZX); buyer_gstin (exp=07AAECM3344B1ZX, got=29AAACS9012D1ZK); invoice_number (exp=UN-C013/26-27, got=None); invoice_date (exp=2026-06-24, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=1200.00, got=0.00); total_amount (exp=1416.00, got=0.00) | Blocking rules: `BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
- **`layout_c_retail_trader_4.png`** — Misses: buyer_gstin (exp=07AAECM3344B1ZX, got=None); invoice_number (exp=UN-C014/26-27, got=None); invoice_date (exp=2026-08-07, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=4500.00, got=0.00); total_amount (exp=4725.00, got=0.00) | Blocking rules: `BUYER_GSTIN_CHECKSUM, BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
- **`layout_c_retail_trader_5.png`** — Misses: buyer_gstin (exp=07AAECM3344B1ZX, got=None); invoice_number (exp=UN-C015/26-27, got=None); invoice_date (exp=2026-10-10, got=None); place_of_supply (exp=07-Delhi, got=None); taxable_value (exp=3400.00, got=0.00); total_amount (exp=4012.00, got=0.00) | Blocking rules: `BUYER_GSTIN_CHECKSUM, BUYER_GSTIN_MATCH, FY_DATE_RANGE, GRAND_TOTAL, LINE_TO_HEADER_TAX, POS_MISMATCH, REQUIRED_FIELDS`
