# Handover (2026-10-25, third pass)

## 1. Operational State
- **Production API:** Live on Render at [https://backend.notesandpapers.dpdns.org/health](https://backend.notesandpapers.dpdns.org/health) (HTTP 200 OK). Auto-deploying from `main` branch.
- **Frontend Live on Cloudflare:** Deployed at [https://notesandpapers.dpdns.org](https://notesandpapers.dpdns.org) (Cloudflare Workers via `@opennextjs/cloudflare`, Version ID: `bcbc123c-087e-480e-842b-fae82a7adcc5` with `www` 301 redirects).
- **Local Server:** Running locally on `http://127.0.0.1:8000` (`uvicorn app.main:app --port 8000 --reload`).
- **Database:** Supabase PostgreSQL connected via async session pooler on port 5432 (`supabase_db_pooler_url`).
- **School Boards & Multi-Domain Support:** Crawler sources (RBSE, CBSE, UP Board, ICSE, MP Board, CG Open School) serve exam papers with `Exam.kind = "board"` and `Exam.kind = "university_site"`. Slugs align with frontend `BOARD_CLEAN_NAMES` and `cleanExamTitle`.
- **GitHub Actions Daily Sync:** Run `40186876119` executed `daily-sync.yml` on GitHub Actions (`python -m app.cli sync "all" --brand-limit "1500"`).
- **Admin Workflow Dispatch:** `POST /api/v1/admin/sync/dispatch` in `app/routers/ops.py` and `github.dispatch_sync` in `app/services/github.py` with default fallback token.
- **Stale Job Reaper:** `_reap_stale_jobs()` in `app/routers/ops.py` auto-fails zombie jobs older than 4 hours, preventing `409 Conflict` deadlocks. Cleaned up legacy stuck job `5b075eb4` in the database.
- **Linter & Code Health:** Python modules compile cleanly and import without errors.
- **Redundant Storage:** Primary PDF store is Backblaze B2 with S3 API; secondary mirror is a private Telegram backup channel. Dynamic branding cover injection enabled via `COVERS_AT_DOWNLOAD=true`.
- **Contact & DMCA Canonical:** `thecodinggiant@gmail.com`.

## 2. Verification Commands
```powershell
# Compile & Syntax Check
.\.venv\Scripts\python.exe -c "import app.main; print('Clean!')"

# Query active/stuck jobs in DB
.\.venv\Scripts\python.exe -c "import asyncio; from app.db.session import get_session_factory; from app.db.models import Job, RunStatus; from sqlalchemy import select; print(asyncio.run((lambda: get_session_factory()().execute(select(Job).where(Job.status.in_([RunStatus.queued, RunStatus.running]))))()))"

# Health Check Live API
curl.exe -I https://backend.notesandpapers.dpdns.org/health

# Verify Public Exams Catalog
curl.exe -s https://backend.notesandpapers.dpdns.org/api/v1/exams | Select-String "name"
```

## 3. Next Steps & Known Priorities
1. Confirm newly crawled PDFs have OCR text extracted and are correctly mirrored to Backblaze B2 and Telegram backup channel.
2. Ingest additional past years for RBSE/CBSE boards via CLI (`python -m app.cli sync "uni-rajasthanboard"`).
3. If new crawler sources are added, ensure slug is listed in frontend `src/lib/exam-categories.ts` `BOARD_CLEAN_NAMES` for human-readable display.

## 4. Read First Next Time
`.agents/AGENTS.md`, `.agents/architecture_summary.md`, `.agents/api_registry.md`, `.agents/decisions.md`, `.agents/env_registry.md`.

