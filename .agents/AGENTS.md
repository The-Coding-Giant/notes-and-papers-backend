# Backend Agent Rules (notes-and-papers-backend-repo)

Read first: `backend_master_template_fastapi_postgresql.md` (prime directives), then this document and `architecture_summary.md`. Update these files as you work; update `handover.md` before stopping.

## Project in One Line
FastAPI + SQLAlchemy (asyncpg) backend, search engine, and automated PDF ingestion pipeline for the Rajasthan University / competitive exam previous-year papers platform. Serves the Next.js frontend (`notes-and-papers-frontend-repo`).

## Non-Negotiables & Prime Directives
1. **Never drop or wipe database tables.** The production database is hosted on Supabase PostgreSQL with thousands of live papers, subjects, and files. Destructive DDL (`DROP TABLE`, `TRUNCATE`, dropping columns) is strictly forbidden.
2. **Flag, never delete.** Scrapers and sync pipelines must never delete missing records; mark them `missing_from_source = true` or `status = 'unpublished'`.
3. **Database Connectivity:** Uses SQLAlchemy 2.0 with async engine (`postgresql+asyncpg://`). All connections must route through Supabase Session Pooler on port `5432` (`supabase_db_pooler_url` in `.env`). Do not use direct port 6543 unless specifically required for non-pooled administrative sessions.
4. **API Contracts Stay Synchronized:** Any endpoint change in `app/routers/` must be reflected in `app/schemas/` and mirrored in the frontend's `src/lib/api/types.ts`.
5. **No Secrets in Source:** All credentials (JWT secret, Backblaze B2 keys, Telegram tokens, Supabase service keys, Resend API key) reside strictly in `.env`.
6. **File Storage & Ingestion:**
   - PDFs are stored in Backblaze B2 via its S3-compatible API.
   - Dual-backup redundancy: Every downloaded PDF is uploaded to Backblaze B2 and backed up to a dedicated Telegram channel (plus optional Google Drive).
   - Watermark removal: Uses `RapidOCR` (`rapidocr-onnxruntime`) and `PyMuPDF` to locate and replace source watermarks before dynamic front/back cover stamping.
7. **Contact & DMCA Canonical:** `thecodinggiant@gmail.com` is the official email for reports, contact requests, and takedowns.

## Essential Verification & Run Commands
- **Start Local Server:**
  ```powershell
  .\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000 --reload
  ```
- **Lint & Code Format:**
  ```powershell
  .\.venv\Scripts\ruff.exe check app
  .\.venv\Scripts\ruff.exe format --check app
  ```
- **System Health Diagnostics:**
  ```powershell
  .\.venv\Scripts\python.exe -m app.cli check
  ```
- **Scraper / Sync Pipeline:**
  ```powershell
  .\.venv\Scripts\python.exe -m app.cli run --source uor
  .\.venv\Scripts\python.exe -m app.cli brand --limit 50
  .\.venv\Scripts\python.exe -m app.cli sync --source uor
  ```
- **Database Migrations:**
  ```powershell
  .\.venv\Scripts\python.exe -m alembic upgrade head
  ```
