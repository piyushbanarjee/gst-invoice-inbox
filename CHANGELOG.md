# Changelog

All notable changes to this project will be documented in this file.

## [1.0.0] - 2026-12-25

### Added
- **Data Model & Storage (Phase 1):** SQLModel/SQLite schema with `User` (incl. `must_change_password`), `Client`, `ClientMembership`, `FinancialYear`, `Document`, `Invoice`, `LineItem`, `ValidationResult`, `AuditLog`, and `FailedIngestion`, plus a reproducible 150-invoice synthetic generator (`scripts/generate_samples.py`) with 40 planted GST errors.
- **Extraction & Validation Pipeline (Phase 2):** Auto-routing extractor using PyMuPDF for text PDFs and Pillow + Tesseract OCR (with projection-profile deskewing, unsharp masking, and OSD/90°/180°/270° rotation fallback), generic Indian invoice label aliases, optional Ollama structured-extraction hook using `ExtractedInvoice.model_json_schema()`, deterministic GST validation rules (including `REQUIRED_FIELDS`, `NON_NEGATIVE_AMOUNTS`, `BUYER_GSTIN_CHECKSUM`, `BUYER_GSTIN_MATCH`, `FY_DATE_RANGE`, `LINE_TO_HEADER_TAX`, and overridable `POS_MISMATCH` warning), and end-to-end processing pipeline.
- **Auth, RBAC, Review APIs, Exports & Frontend (Phase 3):** `bcrypt` + JWT auth (strict `JWT_SECRET` check when `SEED_ON_STARTUP=false`, login rate limiting, min 10-char passwords, forced password-change flow), strict per-client isolation, client/FY/staff management APIs & UI, editable line items, hard approval gate (`409` on failing errors / missing supplier name / unconfirmed 0 line items / missing POS override reason), balanced Tally XML exports with structural validator (`validate_tally_xml`), formula-escaped CSV / Monthly Purchase Register exports with explicit exclusion tracking, idempotent demo seeding, and a React + Vite UI.
- **Benchmarking, Automation & Packaging (Phase 4):** 150-invoice and 15-unseen-layout accuracy evaluators (`scripts/evaluate_accuracy.py`, `scripts/evaluate_unseen.py`), per-client watched-folder auto-ingestor (`backend/app/services/watcher.py`) with failed-ingestion UI, Docker + nginx one-command packaging (`docker-compose.yml`), `.env.example`, and complete `README.md`.

### Limitations
- Extraction benchmark results use synthetic invoices and may not generalize to varied real invoice layouts.
- Local HTTP does not configure reverse-proxy TLS; production database migrations beyond the SQLite development setup are not included.
- The optional Ollama structured-extraction path has not been benchmarked against the 150-invoice dataset.
