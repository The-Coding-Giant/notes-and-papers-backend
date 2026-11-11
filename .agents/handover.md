# Handover (2026-11-11, fourth pass)

## 1. Operational State
- **Production API:** Live on Render at [https://notes-and-papers-backend.onrender.com/healthz](https://notes-and-papers-backend.onrender.com/healthz) and [https://backend.notesandpapers.dpdns.org/health](https://backend.notesandpapers.dpdns.org/health) (HTTP 200 OK). Auto-deploying from `main` branch (Commit `2fa97f5`).
- **Frontend Live on Vercel & Cloudflare:** Deployed at [https://notes-and-papers-frontend-5ywo31agi-the-coding-giants-projects.vercel.app](https://notes-and-papers-frontend-5ywo31agi-the-coding-giants-projects.vercel.app) and [https://notesandpapers.dpdns.org](https://notesandpapers.dpdns.org).
- **Two-Way Support & Helpdesk Capabilities (ADR-014 & ADR-015):**
  - **Student Inquiries (`POST /api/v1/contact`):** Accepts `{name, email, message, reason}` with rate limit increased to 30 requests/hour.
  - **Student Ticket Lookup (`GET /api/v1/contact/my`):** Returns recent inquiry status and threaded admin responses for the given email.
  - **Admin Report Threading (`PATCH /api/v1/admin/reports/{id}`):** Accepts optional `reply` parameter, automatically appending `\n\n[Admin Reply]: <text>` to the report details.
  - **Flexible Report Filtering (`GET /api/v1/admin/reports`):** Relaxed `status` literal constraint to prevent 422 errors; added `email` and `q` search parameters.
- **Local Server:** Running locally on `http://127.0.0.1:8000` (`uvicorn app.main:app --port 8000 --reload`).
- **Database:** Supabase PostgreSQL connected via async session pooler on port 5432 (`supabase_db_pooler_url`).
- **School Boards & Multi-Domain Support:** Crawler sources (RBSE, CBSE, UP Board, ICSE, MP Board, CG Open School) serve exam papers with `Exam.kind = "board"` and `Exam.kind = "university_site"`. Slugs align with frontend `BOARD_CLEAN_NAMES` and `cleanExamTitle`.
- **Admin Workflow Dispatch:** `POST /api/v1/admin/sync/dispatch` in `app/routers/ops.py` and `github.dispatch_sync` in `app/services/github.py` with default fallback token.
- **Stale Job Reaper:** `_reap_stale_jobs()` in `app/routers/ops.py` auto-fails zombie jobs older than 4 hours, preventing `409 Conflict` deadlocks.
- **Linter & Code Health:** Python modules compile cleanly and import without errors (`ruff check`, `py_compile`).
- **Redundant Storage:** Primary PDF store is Backblaze B2 with S3 API; secondary mirror is a private Telegram backup channel. Dynamic branding cover injection enabled via `COVERS_AT_DOWNLOAD=true`.
- **Contact & DMCA Canonical:** `thecodinggiant@gmail.com`.

## 2. Verification Commands
```powershell
# Compile & Syntax Check
.\.venv\Scripts\python.exe -m py_compile app/routers/admin.py app/routers/public.py app/schemas/admin.py app/schemas/public.py

# Health Check Live API
curl.exe -I https://notes-and-papers-backend.onrender.com/healthz

# Verify Contact Submission via REST
node -e "fetch('https://notes-and-papers-backend.onrender.com/api/v1/contact', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: 'Test', email: 'test@example.com', message: 'Ping', reason: 'support_chat'})}).then(r => r.json().then(d => console.log(r.status, d)))"
```

## 3. Next Steps & Known Priorities
1. Monitor Render auto-deploy logs for commit `2fa97f5` to ensure `GET /contact/my` is live.
2. Ingest additional past years for RBSE/CBSE boards via CLI (`python -m app.cli sync "uni-rajasthanboard"`).
3. If new crawler sources are added, ensure slug is listed in frontend `src/lib/exam-categories.ts` `BOARD_CLEAN_NAMES` for human-readable display.

## 4. Read First Next Time
`.agents/AGENTS.md`, `.agents/architecture_summary.md`, `.agents/api_registry.md`, `.agents/decisions.md`, `.agents/schema_registry.md`.

