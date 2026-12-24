# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

### Fixed
- Prevent edits to approved or rejected invoices until they are reopened with an audited reason; add field-level line-item audit snapshots.
- Tighten total checks, reconcile line items with invoice headers, normalize invoice-number duplicate checks, and revalidate approved invoices during exports.
- Check upload signatures, limit PDFs to 20 pages, sanitize bulk processing errors, attribute watched-folder uploads to a configured user or active admin, and use Ollama's JSON schema mode.
- Add admin user activation/password reset, validate financial-year labels and dates, and paginate document listing.

### Limitations
- Extraction benchmark results use synthetic invoices and may not generalize to varied real invoice layouts.
- Local HTTP does not configure reverse-proxy TLS; production database migrations beyond the SQLite development setup are not included.

## [1.0.0] - 2026-12-23

### Added
- **Data Model & Storage (Phase 1):** SQLModel/SQLite schema with `User`, `Client`, `ClientMembership`, `FinancialYear`, `Document`, `Invoice`, `LineItem`, `ValidationResult`, and `AuditLog`, plus foreign-key enforcement and a reproducible 150-invoice synthetic generator (`scripts/generate_samples.py`) with 40 planted GST errors.
- **Extraction & Validation Pipeline (Phase 2):** Auto-routing extractor using PyMuPDF for text PDFs and Pillow + Tesseract OCR for images/scanned PDFs, deterministic regex/layout parser, optional Ollama structured-extraction hook, 7 pure-Python GST validation rules (`GSTIN_FORMAT`, `GSTIN_CHECKSUM`, `POS_MISMATCH`, `TAX_SPLIT`, `LINE_TOTALS`, `GRAND_TOTAL`, `DUPLICATE_INVOICE`), and end-to-end processing pipeline.
- **Auth, RBAC, Review APIs, Exports & Frontend (Phase 3):** `bcrypt` + JWT auth (`POST /api/auth/login`, `GET /api/auth/me`), strict per-client isolation enforced via `ClientMembership`, dashboard summary, single/bulk upload, authenticated file preview, field-level edit with automatic `AuditLog` entries and re-validation, approve/reject workflow, CSV / Tally XML / Monthly Purchase Register exports (approved invoices only), idempotent demo seeding, and a React + Vite UI.
- **Benchmarking, Automation & Packaging (Phase 4):** Full 150-invoice accuracy evaluator (`scripts/evaluate_accuracy.py` generating `reports/extraction_accuracy.md` and `.json`), optional watched-folder auto-ingestor (`backend/app/services/watcher.py`), Docker + nginx one-command packaging (`docker-compose.yml`), `.env.example`, and complete `README.md`.
