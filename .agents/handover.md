# Handover (2026-12-30, overviews, indexing rule, questions)

- `paper-articles` writes the overview stored in table `paper_content` (JSON `content`: about, pattern, topics, tips, faqs, **questions**). Overviews live in the database, not in Backblaze.
- New `questions` field: up to 8 real questions printed in the paper, with `marks`, and `a` only when the PDF itself prints an answer or key. No model-written answers. LaTeX is converted to plain text by `_plain_math()`.
- `python -m app.cli paper-articles --top N [--refresh] --apply`: `--refresh` adds `questions` to overviews that lack it (ranked pages first); without it, only papers with no overview are written. Rate: about 12 requests a minute on the Gemini free tier; the run resumes after a crash.
- **Candidate rule:** only pages that are indexed get an overview: slug in setting `seo_protected_slugs` (pages Google showed + current-cycle RBSE), or a current-cycle RBSE slug (`^rajasthan-board-.*(half-yearly|hy|model|unit-test|pre-board).*-202[67]$`), or `content_text` >= 300 chars. Thin pages stay noindex.
- Sitemap and the `indexable` flag share `_substantial()` in `app/routers/public.py`: overview OR >= 300 chars OR protected slug. A page with an overview is always indexable.
- Daily jobs (GitHub Actions, also runnable locally with the prod env): `sync all --brand-limit 150`, `seo-sync`, `rollup-events --apply`, `purge-old-data --apply`, `daily-outreach --posts 2 --apply`. Run on 2026-12-30: 0 new papers, 3 days rolled up, 2 channel posts.

# Handover (2026-12-15, mobile search and downloads)

- Paper search accepts Hindi subject aliases and normalizes known abbreviations. Recognized board and class terms become catalogue filters.
- The public download policy reports zero guest downloads when the storage-error rule requires login.

# Handover (2026-12-11, fuzzy search)

- Search tries the existing exact and prefix matching first. The fallback checks paper titles and catalogue fields for common one-letter typos, including swapped letters in abbreviations. Autocomplete uses the same typo matching when exact suggestions are empty.
- Verified exact results, typo matches, suggestions, filters, and facets against local PostgreSQL fixtures.

# Handover (2026-12-09, browser download history)

- Paper download history stays in the frontend's browser storage. The API sends the PDF or signed link without writing download history, per-paper download counts, or download analytics. Existing hourly limits and the guest cookie still control access.
- Cached clients can send older download events, but the API skips those events and paper download page views, including in mixed batches. Reports and new rollups omit download metrics. Existing Backblaze summaries remain in storage and are excluded from download reporting.
- Migration `0013` clears the legacy downloads table, download events and download page views, and sets legacy paper counters to zero. Database tables, columns, paper files, and bookmarks remain in place. The data cannot be restored by Alembic downgrade.
- Production rollout: start the updated API and workers with automatic migrations disabled for the cutover, then apply `0013` after the previous instances have stopped writing. Verify the downloads table is empty, matching events are absent, and counters are zero. Older API response shapes retain empty or zero legacy download fields.

# Handover (2026-11-28, database size / analytics summaries)

- **Why:** Supabase free = 500 MB. `events` grew ~15-20 MB/day (390k rows in 5 weeks) and `papers` holds ~190 MB of search data (`search_vector` 72 MB, `content_text` 44 MB, GIN index 45 MB).
- **Daily summaries (`app/services/rollup.py`, CLI `rollup-events [--apply] [--keep-days 3]`):** every complete UTC day older than KEEP_RAW_DAYS=3 becomes one small JSON (`stats/daily/<day>.json`, 0.1-6 KB; totals, visits, top pages/sources/papers) plus `stats/index.json` (all days, ~60 KB for 36 days) in the NEW bucket (`NEW_BACKBLAZE_*`). The raw `events` rows of those days are deleted in 20k chunks, only after the summary is stored and its size checked. Nightly step "Summarize analytics" in `daily-sync.yml` (needs the `NEW_BACKBLAZE_*` repository secrets; `continue-on-error`).
- **Readers:** `GET /admin/analytics` and `ranked_downloads` (insights) use live events for recent days and `rollup.read_archive` (index cached 10 min, never raises) for older ones; the response has `archive` info shown as a note on the admin Analytics page. `downloads_total` (overview) = sum of `papers.download_count`; the overview downloads chart fills old days from the archive. If the bucket is unreachable the pages show live days only.
- **Done in production 2026-11-28:** 36 days summarized and verified day by day against the table (all 36 match); 193,221 old events deleted; `events` compacted (drop secondary index, `VACUUM FULL`, recreate `events_type_time_idx`): database 425 MB -> 368 MB.
- **Pending (needs the owner's go-ahead):** cut `papers.content_text` to 3000 chars (measured: search column 71.7 -> 14.7 MB, text 43.5 -> 13.2 MB, `papers_fts` index smaller), then `VACUUM FULL papers` with the GIN index dropped first (keeps the temporary copy under 500 MB; locks `papers` for seconds, run off-peak). New text is capped at 3000 chars by a `Paper.content_text` validator (`CONTENT_TEXT_LIMIT`) and by `ocr.py`.
- **Retention (`app/services/retention.py`, CLI `purge-old-data [--apply]`, nightly step in `daily-sync.yml`):** support conversations idle for 7+ days are deleted with their messages (cascade); the audit log is no longer written (`AUDIT_LOG_ENABLED`, default false; `admin.audit()` returns early, call sites unchanged) and its rows are purged (if re-enabled: rows older than 7 days). First dry run on production: 32 conversations (82 messages) and 148 audit rows would go. The privacy page states the 7-day chat rule.
- Lesson: deleting rows does not shrink the database; only `VACUUM FULL` (or a rewrite) returns the disk space, and it needs room for a compact copy.

# Handover (2026-11-27, storage / bandwidth pass)

## What changed today (backend)

- **Hosting reality:** the API runs on **Render free** at `https://backend.notesandpapers.dpdns.org` (a NEW workspace; service `notes-and-papers-backend-j65y`, custom domain moved to it). The first workspace was suspended by Render's **5 GB/month bandwidth** cap (the free allowance is 5 GB, not 100 GB). Database is Supabase **Seoul** (`ap-northeast-2`, transaction pooler :6543), the API is in Oregon: every query costs ~150 ms. The container runs `alembic upgrade head` at start, so a new migration applies on deploy (0009 was also applied by hand on 2026-11-27 before deploy; it is additive).
- **DB pool:** `app/db/session.py` now `pool_size=15, max_overflow=25, pool_timeout=30` (10 connections ran out and every endpoint returned 500 "QueuePool limit"). `/papers/{slug}/download` calls `session.close()` right after the lookup so a slow PDF transfer never holds a connection.
- **Analytics:** `POST /events` and the new `POST /events/batch` (max 50) only enqueue into an in-memory `asyncio.Queue`; a background task writes batches every 5 s (up to 5,000 queued, extra dropped). Analytics adds `hourly` (days<=2, India time) and `top_sources` (from `events.meta->>'src'` of a visit's first page view). `/admin/overview` accepts `days>=1`.
- **Free downloads:** `GET /papers/{slug}/download` also accepts header `X-Free-Download: <REVALIDATE_SECRET>` (constant-time compare). The website counts each signed-out visitor's 2 free downloads in the `np_free` cookie and calls the API with that header; without it a signed-out request is 401 as before.
- **Covers:** shipped cover PDFs were recompressed from ~2.9 MB to ~385 KB each (`public/Notes_and_Papers_*.pdf`, links and text intact; untouched originals are in git history). A finished PDF is now ~0.55 MB bigger than the paper, not ~6 MB.

## PDF serving: new bucket -> old bucket -> Telegram (`app/services/filesend.py`)

- **Two Backblaze accounts.** OLD bucket `my-pdf-vault` (`BACKBLAZE_*`, ~12,800 files, ~6.5 GB of the 10 GB free; free **Class B cap 2,500 reads/day**: past it every call is `403 Forbidden` until 00:00 UTC = 05:30 IST). NEW bucket `firstpdfvault` (`NEW_BACKBLAZE_*`, a second account, region eu-central-003) holds the **finished PDF (paper + covers) of the most downloaded papers** under the SAME key. The B2 **master key does not work with the S3 API** ("Malformed Access Key Id"): the app uses a key limited to the bucket (`notes-papers-api`, list/read/write/delete), created with the native API v2 (`b2_create_key`; v3 refuses it).
- **Marker:** `files.in_new_bucket` (migration `0009`, default false). `file_response()`: if marked and the new bucket is configured -> HEAD + signed 302 link from the new bucket; on any failure (down, over cap, missing) -> the old-bucket logic below; unmarked papers go straight to the old bucket. Old-bucket logic: `needs_covers` papers are built by the API (read stored original, add covers, stream; then `_promote`), finished papers get a signed 302 link; if the old bucket fails -> Telegram copy (covers added when the copy is a bare original, `_has_covers`). All three failing -> 503.
- **Cap detection (circuit breaker):** each bucket is probed with a real request at least every `PROBE_EVERY_SECONDS=120`; a failed probe/read trips it for `TRIP_SECONDS=300` and requests go straight to the next source. Known gap: links already handed out between the cap being hit and the next probe can fail in the visitor's browser. A missing marked file is remembered for 120 s per key.
- **`_promote` (replace in place):** after an API-built download, the finished PDF REPLACES the stored one (same key, `needs_covers=false`, `size_bytes` updated, router lookup cache cleared) **only after the Telegram original is verified** (fetched and SHA-256 equals `files.sha256`, or uploaded from a SHA-verified original). `files.sha256` stays the ORIGINAL's hash (so stored bytes != sha for finished papers: never compare them). Telegram always keeps the untouched original.
- **Telegram fallback alerts:** no per-file e-mail any more; one Telegram message at most every 30 minutes (`_note_backup_served`).
- **CLI (run from this folder, production env via `deploy-env/render-full.env` when run locally):**
  - `python -m app.cli promote-covers --top N [--apply]` builds/replaces the old-bucket copy of the N most downloaded papers (verified against Telegram).
  - `python -m app.cli new-bucket-sync --top N [--apply] [--rebuild]` puts the finished PDF of the top N (downloads, then views) into the new bucket and marks the rows; source = Telegram original (SHA-verified) else old bucket; covers added if missing and REQUIRED in the result; upload size read back before marking; also finishes the old copy when the source was the verified Telegram original. Already-marked papers are skipped (`--rebuild` after a cover change). **Done 2026-11-27: top 100 (85.7 MB, 0 failures).** Next: `--top 500` (~0.4 GB).
- **Env on Render:** `NEW_BACKBLAZE_KEY_ID`, `NEW_BACKBLAZE_APPLICATION_KEY`, `NEW_BACKBLAZE_BUCKET`, `NEW_BACKBLAZE_ENDPOINT` (see `env_registry.md`); empty = new bucket off (old behaviour).
- Verified live (2026-11-27): top papers -> 302 to `firstpdfvault`; the website route with `?mode=url` returns the same link; a paper outside the top 100 is still sent by Render from the Telegram copy while the old bucket is over its cap.

## Open items / security notes

- Raise the OLD account's daily cap (Backblaze Caps & Alerts) or move more papers to the new bucket; until then papers outside the top set go through Render (bandwidth) from Telegram.
- Not built: cleanup of unused finished copies after a cover change, a lock against two simultaneous builds of one paper, per-IP limit for free downloads (a cleared cookie resets the count).
- `backend.notesandpapers.in` not created; the site still calls `backend.notesandpapers.dpdns.org` (keep it for at least a year).
- Security TODO (still open): hard-coded GitHub token default in `app/core/config.py` (`github_token_dispatch`); secrets, the Telegram bot token and the B2 master key were pasted into chats (user accepted the risk; rotate the master key and bot token when convenient).
- Commits of this pass (all on `main`): `324c732`, `d0669e3`, `5f2c163`, `e0f5b42`, `a740040`, `427ea67`, `6b34d70`, `d62a4b5`, and earlier `2276daa`, `dbbbfee`, `d102730`, `12ea9ae` (notesandpapers.in stamp). No backend mirror repo exists.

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


