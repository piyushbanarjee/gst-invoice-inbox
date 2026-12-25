# Alternate-Layout Benchmark Report (15 Invoices)

Re-tested benchmark measuring the deterministic regex/layout parser (no LLM, no layout-specific memorization) against 3 distinct invoice templates. These layouts were generated separately from the main 150-invoice benchmark, then re-tested after adding generic Indian invoice label aliases, so this is not a strictly unseen holdout:

1. **`layout_a_swapped_corp`** (3 PDF, 2 PNG): Swapped **Buyer on Left / Supplier on Right**, `Tax Invoice No`, `Bill Date`, `Supply State`, `Subtotal (Taxable)`, `CGST @9%`, `Rounding`, `Grand Total (INR)`.
2. **`layout_b_vertical_mono`** (3 PDF, 2 PNG): Single-column vertical layout, `DD/MM/YYYY` dates, `Seller GSTN` / `Buyer GSTN`, `Net Taxable`, `Central Tax`, `State Tax`, `Integrated Tax`, `Invoice Total`.
3. **`layout_c_retail_trader`** (3 PDF, 2 PNG): `Bill No.`, `Dated`, `PoS`, `GST Reg`, `Total Before Tax`, `Adj`, `Payable Amount (INR)`.

- **Validation routing:** `3/15` invoices were routed to `needs_review` by blocking validation rules (including `SUPPLIER_NAME_REQUIRED` for missing supplier names) instead of passing silently.

## Field-Level Accuracy by Layout

| Field | Layout A (5) | Layout B (5) | Layout C (5) | Overall (15) |
| --- | ---: | ---: | ---: | ---: |
| `supplier_name` | 2/5 (40%) | 5/5 (100%) | 5/5 (100%) | 12/15 (80.0%) |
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

- `supplier_name` scored `12/15 (80.0%)` overall (layout_a_swapped_corp 2/5, layout_b_vertical_mono 5/5, layout_c_retail_trader 5/5); the other 12 fields scored `15/15 (100.0%)`. Missing supplier names (e.g. swapped two-column PDF party blocks whose name is not directly below a supplier label) are left `None` rather than guessed from buyer names or table headers.
- Unlike the main 150-invoice benchmark (100% PDF fields), these alternate vendor templates still expose alias and column-order gaps in a pure regex parser; the supplier-name field is scored here so missing extractions are visible.
- Because the strict validator requires `SUPPLIER_NAME_REQUIRED`, `REQUIRED_FIELDS`, `BUYER_GSTIN_MATCH`, `FY_DATE_RANGE`, and arithmetic reconciliation, imperfectly parsed invoices are safely routed to `needs_review` rather than silently approved.
- Enabling the optional Ollama structured-extraction adapter (`OLLAMA_BASE_URL` / `OLLAMA_MODEL`) is the intended path for handling arbitrary third-party vendor templates in production.

## Per-Invoice Breakdown

- **`layout_a_swapped_corp_1.pdf`** — Misses: supplier_name (exp=Orion Packaging LLP, got=None) | Blocking rules: `SUPPLIER_NAME_REQUIRED`
- **`layout_a_swapped_corp_2.pdf`** — Misses: supplier_name (exp=Bharat Steel Works, got=None) | Blocking rules: `SUPPLIER_NAME_REQUIRED`
- **`layout_a_swapped_corp_3.pdf`** — Misses: supplier_name (exp=Southern Freight Co, got=None) | Blocking rules: `SUPPLIER_NAME_REQUIRED`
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
