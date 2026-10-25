# Handover (2026-10-25)

## 1. Operational State
- **FastAPI Server:** Running locally on `http://127.0.0.1:8000` (`uvicorn app.main:app --port 8000 --reload`). Interactive Swagger docs available at `http://127.0.0.1:8000/docs`.
- **Database:** Supabase PostgreSQL connected via async session pooler on port 5432 (`supabase_db_pooler_url`).
- **Linter & Code Health:** Ruff check passes with 0 errors (`.\.venv\Scripts\ruff.exe check app`).
- **GitHub Actions Daily Sync:** Run dispatched via GitHub API (Run ID: `40164430941`, workflow `daily-crawl.yml`).
- **Domain Taxonomy:** Database records classified into `'exam'` (competitive tests), `'board'` (school education boards), and `'university'` (sister universities).
- **Redundant Storage:** Primary PDF store is Backblaze B2 with S3 API; secondary mirror is a private Telegram backup channel. Dynamic branding cover injection enabled via `COVERS_AT_DOWNLOAD=true`.
- **Contact & DMCA Canonical:** `thecodinggiant@gmail.com`.

## 2. Verification Commands
```powershell
# Linting
.\.venv\Scripts\ruff.exe check app

# System Health Check
.\.venv\Scripts\python.exe -m app.cli check

# Scrape / Sync Test
.\.venv\Scripts\python.exe -m app.cli sync --source uor
```

## 3. Next Steps & Known Priorities
1. Monitor GitHub Actions daily sync completion (`https://github.com/The-Coding-Giant/notes-and-papers-backend/actions/runs/40164430941`).
2. Verify periodic crawl run records in `crawl_runs` table.
3. Validate that newly crawled PDFs have OCR text extracted and are correctly mirrored to Backblaze B2 and the Telegram backup channel.

## 4. Read First Next Time
`.agents/AGENTS.md`, `.agents/architecture_summary.md`, `.agents/api_registry.md`, `.agents/schema_registry.md`.
