# Reliability and security remediation plan

This plan triages the external audit against the repository and the product brief: a small-office, multi-client GST invoice inbox with extraction, validation, human review, exports, audit history, and folder ingestion.

## Phase 0 — Establish a current baseline (complete)

- Confirm the working tree and default branch. GitHub reports `master` at `8d025752a52e5c3184ca6d7d09e359cf27256b2d`, matching this checkout. A local fetch is blocked because `.git` is mounted read-only.
- Check the active Node.js release. This environment has Node `24.24.0`; the current LTS is `26.15.1`. The frontend container now builds on Node `26.15-alpine`; installing a different host runtime is not possible through the available version managers in this environment.
- Audit findings C1–C3 are confirmed and are the first implementation tranche below. The remaining findings need targeted verification before being treated as requirements; several depend on deployment topology or business policy.

## Phase 1 — Close critical authentication and input failures (in progress)

- Enforce forced password changes on authenticated API operations while allowing `/api/auth/me` and `/api/auth/change-password`.
- Require a strong non-default JWT secret in every startup mode; make demo seeding opt-in and keep demo shortcuts out of production builds.
- Reject passwords longer than bcrypt's 72-byte input limit with HTTP 422.
- Preserve first-run setup by adding an interactive one-time administrator bootstrap command.
- Add regression coverage and align setup documentation.

## Phase 2 — Bound ingestion work and make failures observable

- Move synchronous OCR, PDF parsing, and optional Ollama calls off async request handlers; use asynchronous or worker-backed execution with bounded concurrency.
- Add bulk file count/aggregate size limits and apply the same file-size limit to watched-folder ingestion before reading file contents.
- Persist and log bulk ingestion failures consistently; make watcher configuration behavior match the documented client/user selection options.
- Validate download filenames and rely on framework-safe content disposition handling.

Implementation started alongside Phase 1: PDF/OCR/LLM processing now runs in a threadpool, bulk requests are capped at 10 files and 100 MB total, watched files are limited to 20 MB, root-folder target client configuration is honored, and unexpected bulk failures are logged and recorded. Download responses now use Starlette's safe filename handling.

## Phase 3 — Protect invoice workflow and data consistency (in progress)

- Define and enforce invoice status transitions with typed request bodies and bounded rejection/reopen reasons.
- Specify duplicate semantics for both members of a pair, then revalidate affected invoices when invoice keys or status change. Keep approval and export decisions consistent.
- Constrain monetary inputs and handle non-finite or extreme decimals as validation errors.
- Align supplier-name requirements and validation messages with what reviewers see; document any accounting policy for zero/negative credit-note values before changing those rules.

The review transition guard, bounded reopen request, and constrained monetary/quantity schemas are implemented. Duplicate pair semantics and their recalculation path remain open.

## Phase 4 — Harden operations and tenancy

- Bound login throttling state and configure trusted proxy handling for deployments behind nginx.
- Prevent accidental last-admin lockout and enforce GSTIN uniqueness and client/financial-year ownership checks.
- Add database migration/version management and suitable SQLite concurrency settings for the supported single-office deployment.
- Improve health checks and production container defaults, including port exposure, security headers, and pinned build inputs.

## Phase 5 — Frontend correctness and product fit

- Prevent stale fetches from overwriting a newly selected client/year; avoid clearing untouched fields and losing line-item edits.
- Fix change-password error handling so an incorrect current password remains a form error rather than clearing the session.
- Improve upload feedback and loading states, then add focused UI/API integration coverage.
- Keep the product focused on purchase-invoice intake, GST validation, reviewer decisions, auditability, and ledger exports. Filing, sales invoicing, IRN generation, and real client data remain outside the stated brief.

## Phase 6 — Documentation, quality gates, and audit closure

- Correct remaining verified documentation/configuration mismatches (watch-folder defaults, seeded client labels, validation count, supported environment variables).
- Add regression tests for each accepted issue and a CI workflow for backend tests, frontend build, and lint/type checks where configured.
- Re-run the audit against the implemented behavior and mark each finding fixed, not applicable, or deferred with a concrete reason.

## Scope decisions

- Prompt-injection resistance for local LLM extraction, CSV formula handling, and duplicate detection need design-level safeguards and regression fixtures; they are included in Phases 2–3.
- Migration support, frontend CSP/token storage, distributed rate limiting, and virus scanning may need deployment choices. The first three are operational/security work; virus scanning is not required by the current project brief.
- Claims in the supplied audit are not accepted solely because they appear in the report. Each fix should follow a confirmed code path and preserve the product's accounting semantics.
