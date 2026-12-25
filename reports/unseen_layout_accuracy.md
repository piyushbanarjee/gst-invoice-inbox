# Unseen-Layout Benchmark Report (15 Invoices)

Honest out-of-distribution test measuring the deterministic regex/layout parser (no LLM, no layout-specific memorization) against 3 completely different invoice templates:

1. **`layout_a_swapped_corp`** (3 PDF, 2 PNG): Swapped **Buyer on Left / Supplier on Right**, `Tax Invoice No`, `Bill Date`, `Supply State`, `Subtotal (Taxable)`, `CGST @9%`, `Rounding`, `Grand Total (INR)`.
2. **`layout_b_vertical_mono`** (3 PDF, 2 PNG): Single-column vertical layout, `DD/MM/YYYY` dates, `Seller GSTN` / `Buyer GSTN`, `Net Taxable`, `Central Tax`, `State Tax`, `Integrated Tax`, `Invoice Total`.
3. **`layout_c_retail_trader`** (3 PDF, 2 PNG): `Bill No.`, `Dated`, `PoS`, `GST Reg`, `Total Before Tax`, `Adj`, `Payable Amount (INR)`.

- **Safety net check:** `0/15` invoices with extraction gaps were safely caught by validation (`needs_review` instead of silently passing).

## Field-Level Accuracy by Layout

| Field | Layout A (5) | Layout B (5) | Layout C (5) | Overall (15) |
| --- | ---: | ---: | ---: | ---: |
| `supplier_gstin` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `buyer_gstin` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `invoice_number` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `invoice_date` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `place_of_supply` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `taxable_value` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `cgst_amount` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `sgst_amount` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `igst_amount` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `round_off` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `total_amount` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |
| `line_count` | 5/5 (100%) | 5/5 (100%) | 5/5 (100%) | 15/15 (100.0%) |

## Interpretation

- Unlike the in-distribution 150-invoice benchmark (100% PDF), unseen vendor templates naturally expose alias and column-order gaps in a pure regex parser.
- Because the strict validator requires `REQUIRED_FIELDS`, `BUYER_GSTIN_MATCH`, `FY_DATE_RANGE`, and arithmetic reconciliation, imperfectly parsed unseen invoices are safely routed to `needs_review` rather than silently approved.
- Enabling the optional Ollama structured-extraction adapter (`OLLAMA_BASE_URL` / `OLLAMA_MODEL`) is the intended path for handling arbitrary third-party vendor templates in production.

## Per-Invoice Breakdown

- **`layout_a_swapped_corp_1.pdf`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_a_swapped_corp_2.pdf`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_a_swapped_corp_3.pdf`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_a_swapped_corp_4.png`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_a_swapped_corp_5.png`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_b_vertical_mono_1.pdf`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_b_vertical_mono_2.pdf`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_b_vertical_mono_3.pdf`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_b_vertical_mono_4.png`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_b_vertical_mono_5.png`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_c_retail_trader_1.pdf`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_c_retail_trader_2.pdf`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_c_retail_trader_3.pdf`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_c_retail_trader_4.png`** — Misses: all fields matched | Blocking rules: `none`
- **`layout_c_retail_trader_5.png`** — Misses: all fields matched | Blocking rules: `none`
