# Handover (2026-10-25, second pass)

## 1. Operational State
- **Production API:** Live on Render at [https://backend.notesandpapers.dpdns.org/health](https://backend.notesandpapers.dpdns.org/health) (HTTP 200 OK). Auto-deploying from `main` branch.
- **Local Server:** Running locally on `http://127.0.0.1:8000` (`uvicorn app.main:app --port 8000 --reload`).
- **Database:** Supabase PostgreSQL connected via async session pooler on port 5432 (`supabase_db_pooler_url`).
- **GitHub Actions Daily Sync:** Run `40186876119` actively executing `daily-sync.yml` on GitHub Actions (`python -m app.cli sync "all" --brand-limit "1500"`).
- **Admin Workflow Dispatch:** Added `POST /api/v1/admin/sync/dispatch` in `app/routers/ops.py` and `github.dispatch_sync` in `app/services/github.py` with default fallback token.
- **Stale Job Reaper:** Implemented `_reap_stale_jobs()` in `app/routers/ops.py` to auto-fail zombie jobs older than 4 hours, preventing `409 Conflict` deadlocks. Cleaned up legacy stuck job `5b075eb4` in the database.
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
```

## 3. Next Steps & Known Priorities
1. Monitor GitHub Actions daily sync completion ([Run #40186876119](https://github.com/The-Coding-Giant/notes-and-papers-backend/actions/runs/40186876119)).
2. Confirm Render auto-deploy of commit `280ccb8` (`fix(ops): auto-reap stale jobs and configure default github dispatch token`).
3. Verify newly crawled PDFs have OCR text extracted and are correctly mirrored to Backblaze B2 and Telegram backup channel.

## 4. Read First Next Time
`.agents/AGENTS.md`, `.agents/architecture_summary.md`, `.agents/api_registry.md`, `.agents/decisions.md`, `.agents/env_registry.md`.

