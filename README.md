# GST Invoice Inbox

Multi-client GST invoice intake, extraction, deterministic validation, side-by-side human review, audit logging, and Tally/CSV exports for CA firms.

- **Backend:** Python 3.13, FastAPI, SQLModel/SQLite, PyMuPDF, Pillow + Tesseract OCR (`uv`)
- **Frontend:** React 19 + Vite (served via `nginx` in Docker)
- **Zero paid API keys required** (optional local Ollama hook supported)

---

## Install (under 15 minutes)

### Option A: One-command Docker (recommended)

Requires Docker + Docker Compose.

```bash
cp .env.example .env
docker compose up --build
```

- Web UI: `http://localhost:3000`
- API & docs: `http://localhost:8000/docs`
- Health check: `http://localhost:8000/health`

On first boot, the database is automatically created and seeded with demo users, two clients (`FY 2026-27`), and 12 sample invoices (covering clean PDFs/PNGs and all 5 planted GST error types).

### Option B: Local development (`uv` + `npm`)

Requires Python 3.13, [`uv`](https://docs.astral.sh/uv/), Node 20+, and `tesseract-ocr`.

```bash
# Terminal 1 — Backend
uv --directory backend sync
uv --directory backend run uvicorn app.main:app --reload --port 8000

# Terminal 2 — Frontend
npm --prefix frontend install
npm --prefix frontend run dev
```

Open `http://localhost:5173` (Vite proxies `/api` requests to `http://localhost:8000`).

---

## Demo Credentials

| Role | Email | Password | Access Scope |
| --- | --- | --- | --- |
| Admin | `admin@ca-firm.local` | `admin123` | All clients (Client A & Client B) |
| Staff A | `staff.a@ca-firm.local` | `staff123` | **Client A - Sharma Associates** only |
| Staff B | `staff.b@ca-firm.local` | `staff123` | **Client B - Verma Retail** only |

Staff accounts trying to access another client's invoices, files, dashboard, audit logs, or exports receive `403 Forbidden`.

---

## Configure

All settings are environment variables (see [.env.example](.env.example)):

| Variable | Default | Purpose |
| --- | --- | --- |
| `JWT_SECRET` | dev fallback | Signing key for JWT bearer tokens (override in production) |
| `SEED_ON_STARTUP` | `true` | Seeds demo data on startup only when the `user` table is empty |
| `CORS_ORIGINS` | `http://localhost:3000,...` | Allowed browser origins (comma-separated) |
| `DATABASE_URL` | `sqlite:///./gst_inbox.db` | SQLite/DB connection string |
| `UPLOAD_DIR` | `./uploads` | Directory where UUID-named invoice files are persisted |
| `OLLAMA_BASE_URL` | *(empty)* | Optional local Ollama base URL (e.g. `http://host.docker.internal:11434`) |
| `OLLAMA_MODEL` | *(empty)* | Optional Ollama model name (falls back to regex parser if unreachable) |
| `WATCH_FOLDER_ENABLED` | `false` | Enables background folder polling auto-ingestor |
| `WATCH_FOLDER_PATH` | `/data/watch_inbox` | Folder monitored for new `.pdf`/`.png`/`.jpg`/`.jpeg` files |
| `WATCH_FOLDER_INTERVAL_SECONDS` | `5` | Poll interval in seconds |
| `WATCH_FOLDER_CLIENT_ID` | *(first client)* | Target client ID for auto-ingested files |
| `WATCH_FOLDER_FY_ID` | *(latest FY)* | Target financial year ID for auto-ingested files |
| `WATCH_FOLDER_USER_EMAIL` | *(active admin fallback)* | Explicit active user attributed to watched-folder uploads |

Processed watched-folder files are moved to `<watch_folder>/processed/` (failures move to `failed/` and are recorded in `FailedIngestion`, visible via `GET /api/documents/failed` and in the UI) so they are never re-ingested.

### Local Ollama Setup (Optional)

By default, extraction runs purely with PyMuPDF / Tesseract OCR and the deterministic regex parser (zero external calls). To opt into local LLM structured extraction for complex third-party layouts:

```bash
# 1. Start Ollama locally and pull a JSON-capable model
ollama pull qwen2.5:7b-instruct

# 2. Configure env vars (in Docker on Linux/macOS, use host.docker.internal)
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=qwen2.5:7b-instruct
```

The extractor calls `POST {OLLAMA_BASE_URL}/api/generate` with `format: ExtractedInvoice.model_json_schema()` and validates the JSON response via Pydantic. This path is optional and has not been benchmarked against the 150-invoice suite; if Ollama is unreachable, times out (`15s`), or returns invalid JSON, extraction cleanly falls back to the deterministic regex parser.

---

## Use

1. **Sign in** with any demo account above (the login screen includes click-to-fill shortcuts).
2. **Select Client & Financial Year** in the top bar.
3. **Upload** single or multiple PDF/PNG invoices via the drag-and-drop zone (`POST /api/documents/upload` or `POST /api/documents/bulk-upload`).
4. **Review & Fix:** Open any invoice from the queue for a split-pane view:
   - Left: authenticated original PDF or PNG preview.
   - Right: plain-English GST validation banners, editable fields (`Save & Re-validate` logs every changed field to `AuditLog` and re-runs all 7 rules), `Approve` / `Reject`, Line Items, and inline Audit Trail.
5. **Verify Client Isolation:** Sign in as `staff.a@ca-firm.local` — only Client A appears, and direct API calls for Client B return `403`.
6. **Export (Approved Invoices Only):** Open **Exports & Register** to download:
   - Approved invoices **CSV** (`/api/exports/csv`)
   - **Tally XML** purchase vouchers (`/api/exports/tally-xml`) — includes balanced debit/credit entries and `<TALLYMESSAGE>` ledger master stubs for `GST Purchases` (`Purchase Accounts`), `Input CGST` / `Input SGST` / `Input IGST` (`Duties & Taxes`), `Round Off` (`Indirect Expenses`), and each party (`Sundry Creditors`). Duplicates and unbalanced vouchers are excluded automatically.
   - **Monthly Purchase Register** JSON & CSV (`/api/exports/monthly-register`)

---

## Benchmark Accuracy (150 Synthetic Invoices)

These scores use a generated benchmark and do not represent performance across varied real-world invoice layouts. Human review remains necessary.

Generated via `uv --directory backend run python ../scripts/evaluate_accuracy.py` (full report in [reports/extraction_accuracy.md](reports/extraction_accuracy.md) and [reports/extraction_accuracy.json](reports/extraction_accuracy.json)):

- **PDFs (100):** `100.0%` across all 12 extracted fields.
- **PNGs (50, tilted/noisy/blurred OCR, deskewed):** `100.0%` on `buyer_gstin`, `invoice_date`, `place_of_supply`, `taxable_value`, `cgst_amount`, `sgst_amount`, `round_off`, `total_amount`; `98.0%` on `invoice_number`; `96.0%` on `igst_amount`; `90.0%` on `line_count`; `82.0%` on `supplier_gstin`.
- **Planted-error detection:** **`40/40 (100.0%)`** across `GSTIN_CHECKSUM` (10/10), `TAX_SPLIT` (10/10), `WRONG_TOTAL` (10/10), `POS_MISMATCH` (5/5 — overridable `WARNING` for bill-to/ship-to), and `DUPLICATE_INVOICE` (5/5).
- **Clean false-positive error flags:** `10/110` (`GSTIN_FORMAT`: 8, `GSTIN_CHECKSUM`: 8, `GRAND_TOTAL`: 1, `LINE_TO_HEADER_TAX`: 1, `TAX_SPLIT`: 0 — all genuine OCR character misreads on noisy PNGs).

### Unseen-Layout Benchmark (15 Invoices)

`uv --directory backend run python ../scripts/evaluate_unseen.py` evaluates 3 completely different invoice layouts (swapped buyer/supplier columns, vertical monochrome `DD/MM/YYYY`, and retail/trader labels). See [reports/unseen_layout_accuracy.md](reports/unseen_layout_accuracy.md) — after adding generic Indian invoice label aliases (no layout-specific hardcoding, no LLM), accuracy rose from partial extraction (with `15/15` safely caught by validation) to **`15/15 (100.0%)`** across all 12 fields. Real-world vendor PDFs with more complex layouts still require human review and/or the optional Ollama adapter.

## Deployment limitations

- Local development serves HTTP. Production HTTPS certificates and reverse-proxy TLS termination must be configured by the deployer.
- SQLite is the development database. Production database rollout and schema migrations are not provided.

### Run Tests

```bash
uv --directory backend run pytest -v
```

---

## Troubleshoot

- **Tesseract not found (local dev):** Install via `sudo apt install tesseract-ocr` (Debian/Ubuntu) or `brew install tesseract` (macOS).
- **Port `3000` or `8000` already in use:** Stop the conflicting process or change the host port mapping in `docker-compose.yml`.
- **PDF preview blank in browser:** Ensure requests hit `/api/documents/{id}/file` through the same origin (Vite proxy in dev, nginx in Docker).
- **Reset demo data:** Remove `backend/gst_inbox.db` (or the Docker `gst_data` volume) and restart — seeding re-runs automatically when the DB is empty.
- **Ollama unreachable:** Extraction logs a warning and falls back to the deterministic parser automatically.

---

## Uninstall

### Docker

```bash
docker compose down -v
```

### Local

Delete the generated database, uploads, virtual environment, and frontend dependencies:

```bash
rm -rf backend/gst_inbox.db backend/.venv uploads/* frontend/node_modules frontend/dist
```
