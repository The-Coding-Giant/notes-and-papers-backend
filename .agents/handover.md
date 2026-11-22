# Handover (2026-11-22)

## Operations notes (2026-11-22)

- **Chat:** the first message of a conversation now gets an automatic reply stored as an `admin` message (`FIRST_REPLY` in `app/services/chat.py`; no schema change). The thread preview and unread count still show the user's message so staff see it needs a human answer.
- **GitHub Actions minutes (private repo = ~2,000 free minutes/month):** `daily-sync.yml` now has a 35-minute job limit and step limits; `python -m app.cli sync` stops itself after 28 minutes (override `SYNC_MAX_SECONDS`), dumps every task stack first and marks only its own job failed. `daily-crawl.yml` (legacy, manual per-source "Run now") capped at 45 minutes. Admin "Sync now" dispatches `daily-sync.yml` directly. A normal night with nothing new measured ~4 minutes locally.
- **Backblaze free plan:** 2,500 Class B requests/day, then everything is refused until midnight UTC. `check_stored_files` (weekly) samples 300 random files and stops after 5 errors; `file_response` remembers for 6 h that a file exists (saves one HEAD per download).
- **Scanned papers:** `python -m app.cli ocr-papers [--limit N --exam SLUG --dry-run]` reads PDFs with no text layer (RapidOCR 3.x, Hindi + English, junk filtered). Run on a PC with `pip install rapidocr onnxruntime`; not on Render. `data/ocr_skipped.json` remembers papers with nothing readable.
- **SEO audit rules:** a paper is "thin" only if its own description is missing or tiny; syllabus/notes/mock tests do not need a year; subject pages listing a single paper are `noindex` and excluded from the sitemap.
- **Security TODO:** `app/core/config.py` still has a hard-coded GitHub token default (`github_token_dispatch`, ADR-011). Rotate it, set `GITHUB_TOKEN_DISPATCH` on Render, then remove the default.

# Handover (2026-11-12, fifth pass)

## Publishing cleanup and frontend SEO review (2026-11-15)

- User explicitly keeps the outer workspace local and requests pushing both application repositories. Backend pending changes are documentation plus ignoring generated `data/ocr_skipped.json`; OCR state stays on disk, and audit reports/raw/scraped data are not pushed. No backend application/database changes are needed for the frontend mobile/SEO release. Use a documentation-only `[skip render]` commit to avoid an unnecessary API rollout.
- Frontend SEO review and mobile changes are documented in frontend `docs/SEO-REVIEW.md`. Local verification artifacts remain under `data/reports/seo-review-20261115/` and `mobile-ui-20261115/`. Backend Ruff passed. The nine previously unverifiable years and unconfigured Search Console API are unchanged by this work.

## Workspace cleanup (2026-11-15)

- Removed obsolete root debug logs, scratch Cloudflare experiments, Python bytecode and regenerable frontend/backend caches; 10,484 generated files, 778.57 MiB total across the workspace. Application source, .env files, .venv/node_modules, Git history, OCR state, raw/scraped data and reports were preserved. No running Node/Python processes were found before removing build output.
- Moved root maintenance wrappers into workspace `scripts/`. Moved `dupes_unpublished.json` into `data/reports/dupes-unpublished-20261111.json`; retained its contents. Detailed local cleanup manifest: `data/reports/workspace-cleanup-20261115.json`. Added workspace ignore rules for generated logs/bytecode. No production or database operations were performed.

## Verified production release (2026-11-14; supersedes pending-deployment notes)

- Backend source commit `1f28bdf` pushed to main and deployed by Render. Live readiness 200, authenticated overview 200 with rankings, SEO nine warnings/14,859 unknown index states, anonymous chat 401. No migrations required.
- Frontend source `5c48de6` deployed on **Vercel**, deployment `dpl_6zwt2DzLozuLjbHkU94NuMTx7651` READY and aliased to `https://notesandpapers.dpdns.org`. Authenticated admin/SEO HTML and sampled assets pass; new rankings and SEO controls are visible. Anonymous admin redirects to login and chat BFF returns 401. Existing Cloudflare hosting instructions were outdated; production DNS was preserved. Frontend deployment script/notes corrected.
- Live HTTP/SSR evidence: `data/reports/deployment-20261114/{backend,frontend}.json`. No full browser interaction test or live Google integration was performed. Search Console credentials/property remain unset; eight Army and one RTU paper still need verified dates. Local data/dupes artifacts were excluded from Git. Documentation-only follow-up uses Render's supported `[skip render]` phrase to avoid another API restart.

## 1. Operational State
- **Production API:** Live on Render at [https://notes-and-papers-backend.onrender.com/healthz](https://notes-and-papers-backend.onrender.com/healthz) and [https://backend.notesandpapers.dpdns.org/health](https://backend.notesandpapers.dpdns.org/health) (HTTP 200 OK). Auto-deploying from `main` branch.
- **Database Schema Revision:** `0008` (`0008_support_chat.py`) applied cleanly on Supabase PostgreSQL.
- **Dedicated 1-on-1 Support Chat Engine (`chat_conversations` & `chat_messages` - ADR-016):**
  - Replaced legacy per-message report tickets with dedicated PostgreSQL tables `chat_conversations` and `chat_messages` (with Supabase RLS lockdown & idempotent backfill grouping historical inquiries by unique user email).
  - **One Conversation Per User Guaranteed:** `guest_key` (`UNIQUE`: `email:<lower>` or `guest:<uuid>`) in `app/services/chat.py` guarantees that repeat messages from the same browser or email merge cleanly into ONE single thread and never generate duplicate chats.
  - **Public Guest Endpoints (`app/routers/public.py`):**
    - `GET /api/v1/chat`: Fetches 1-on-1 thread by `guest_id`/`email`/`user` with optional `mark_read=true`.
    - `POST /api/v1/chat/messages`: Appends guest message, increments `unread_by_admin`, resets `unread_by_guest = 0`.
    - `POST /api/v1/chat/read`: Clears guest unread notification count.
    - `POST /api/v1/contact`: Contact form submissions route directly into `append_guest_message` (no duplicate tickets).
  - **Admin Helpdesk Endpoints (`app/routers/admin.py`):**
    - `GET /api/v1/admin/chats`: Unique list of conversations sorted by `last_message_at DESC`.
    - `GET /api/v1/admin/chats/unread`: Lightweight count of unread conversations for the admin sidebar badge.
    - `GET /api/v1/admin/chats/{conversation_id}`: Full chronological message thread; clears `unread_by_admin`.
    - `POST /api/v1/admin/chats/{conversation_id}/messages`: Appends admin reply, clears `unread_by_admin`, increments `unread_by_guest`, writes audit log.
    - `DELETE /api/v1/admin/chats/{conversation_id}`: Deletes conversation.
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

## 2026-11-14 SEO follow-up (current state)

- Live database: original 91 missing-year flags reduced to 9 after 82 audited corrections across two runs. Latest run `data/reports/metadata-repair-applied-20261114T170429Z.json`: six verified JEE dates (LMN A-D 2015-04-04; RST E-F 2014-04-06) and three Drug Inspector practice banks classified mock_test. Remaining: eight Army and one RTU paper without reliable dates. Exact evidence and setup: `docs/SEO-REPAIR.md`.
- User clarified Search Console setup was **none**. Live backend reports unset; both named GitHub secrets absent. All 14,859 URLs remain unknown; never fabricate index results. Latest daily-sync jobs fail before steps; root cause unavailable with current API permissions.
- Added admin-only tracked-URL `/seo/inspect` with Google verdict mapping, failure preservation, audit, 30/min/IP limit. Frontend per-row Check index disabled until configured; Render env names exposed. Code/UI not deployed or committed.
- Verification: isolated PostgreSQL repair preview/apply/idempotence/custom metadata and API auth/verdict/error/audit checks passed (Google fixtures only); live read-back confirms nine warnings and nine follow-up audit rows. Ruff, frontend changed-file ESLint and TypeScript passed. Temporary scripts are removed; preserve report artifacts. Prior chat/admin-crash/activity-ranking changes remain in the worktrees.

