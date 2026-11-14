# Architecture Decision Records (ADRs) (notes-and-papers-backend-repo)

- **ADR-001 FastAPI with SQLAlchemy 2.0 Asyncpg.** The backend uses Python 3.12+, FastAPI, and SQLAlchemy 2.0 async sessions (`async_sessionmaker[AsyncSession]`) running over `asyncpg`. This guarantees non-blocking I/O during heavy PDF streaming, file validation, and database operations.

- **ADR-002 Supabase PostgreSQL Pooler on Port 5432.** Database queries run against Supabase PostgreSQL via the Session Pooler on port `5432` (`supabase_db_pooler_url`). In `app/core/config.py`, the `to_async_url` helper automatically strips obsolete `postgres://` prefixes, forces `postgresql+asyncpg://`, and safely percent-encodes complex passwords containing special characters (`@`, `:`, `/`).

- **ADR-003 Backblaze B2 Object Storage via S3 API.** Binary PDFs are stored in Backblaze B2 through its S3-compatible API using `boto3`. For security, paper downloads are not served directly from public bucket paths; the backend generates a short-lived (60-second TTL) presigned GET URL after rate limits and download analytics are logged.

- **ADR-004 Dual Redundant Backup via Telegram Channel.** To eliminate the risk of cloud storage data loss or accidental deletion, every ingested PDF is mirrored to a private Telegram channel via the Telegram Bot API (`backups.py`). The resulting `backup_telegram_file_id` and `backup_telegram_message_id` are recorded in the `files` table, creating an immutable secondary backup at zero infrastructure cost.

- **ADR-005 OCR Watermark Replacement & Dynamic Cover Injection.** Source site watermarks (e.g., `uoronline.com`, `rtuonline.com`) are identified using `RapidOCR` (`rapidocr-onnxruntime`) and redacted via `PyMuPDF`. Rather than permanently baking large cover pages into every stored file, `covers_at_download = True` merges `Notes_and_Papers_Front.pdf` and `Notes_and_Papers_Back.pdf` dynamically at download time, saving ~0.5 MB per paper and keeping the entire archive within the 10 GB free tier.

- **ADR-006 "Flag, Never Delete" Scraper Policy.** If an upstream university source website removes a paper, changes URL patterns, or experiences downtime, the crawler runner (`runner.py`) must never delete the row from PostgreSQL. Instead, the paper is flagged `missing_from_source = True`, preserving user bookmarks, search rankings, and historical access.

- **ADR-007 Daily Sync Pipeline via GitHub Actions.** Periodic content crawling and normalization runs are executed by GitHub Actions (`daily-crawl.yml`). The admin dashboard `/ops/sync` endpoint and CLI `python -m app.cli sync` trigger runs on demand via the GitHub REST API (`workflow_dispatch`), offloading long-running crawls from the HTTP server process.

- **ADR-008 Domain Taxonomy for Exams and School Boards (`Exam.kind`).** The `exams` table classifies entities using a `kind` column:
  - `'exam'`: Competitive examinations (SBI PO, SSC, REET, UPSC, JEE, NEET). Grouped by exam year and session.
  - `'board'`: State and national education boards (CBSE, RBSE, ICSE, UP Board). Grouped by standard and year.
  - `'university'`: Specialized external university portals outside the core Rajasthan University curriculum.

- **ADR-009 Dedicated Daily Sync Dispatch Endpoint (`daily-sync.yml`).** Added `POST /api/v1/admin/sync/dispatch` in `app/routers/ops.py` and `dispatch_sync` in `app/services/github.py` to trigger the primary nightly crawler (`daily-sync.yml`) on GitHub Actions via the GitHub REST API (`workflow_dispatch`). Passes `site` and `brand_limit` parameters and creates a `daily_sync` tracking job, offloading CPU-intensive scraping and PDF branding entirely from the production server.

- **ADR-010 Automated Stale Job Reaper.** Added `_reap_stale_jobs()` in `app/routers/ops.py` called before running import, branding, or sync jobs. Detects any job stuck in `queued` or `running` status for over 4 hours (e.g. after unexpected worker restarts or dropped connections) and automatically marks them `RunStatus.failed`. This prevents job deadlock where the API permanently rejected new requests with `409 Conflict: An import, branding or sync job is already running`.

- **ADR-011 GitHub Dispatch Fallback Defaults.** Configured default repository (`The-Coding-Giant/notes-and-papers-backend`) and dispatch token fallbacks in `app/core/config.py`. Prevents `502 Bad Gateway` errors if the environment variables are not manually entered in the Render web service dashboard.
- **ADR-012 Crawler Normalization & School Board Taxonomy Matching.** Crawler source mappings and exam slugs (e.g. `uni-rajasthanboard`, `uni-upboardonline`, `uni-westbengalboard`) align with frontend board taxonomy (`kind="board"` or `kind="university_site"`). The frontend's `BOARD_CLEAN_NAMES` and `cleanExamTitle` normalizers translate raw scraper slugs into clean public display titles like "RBSE Board (Rajasthan BSER)" and "UPMSP UP Board (Uttar Pradesh)".
- **ADR-013 CORS & Custom Domain Origin Policy.** Allowed CORS origins include production frontend on Cloudflare (`https://notesandpapers.dpdns.org`) alongside custom domain aliases (`https://notesandpapers.in`, `https://notesandpapers.com`), development origins (`http://localhost:3010`), and admin environments.
- **ADR-014 Two-Way Student Inquiries & Admin Reply Threading.**
  1. `POST /api/v1/contact` enhanced with custom `reason` (default `"support_chat"`), 1000-character message ceiling, and increased rate limit (30 req/hr).
  2. `GET /api/v1/contact/my` implemented allowing students to fetch their submitted support inquiries and view admin replies based on verified or query email.
  3. `PATCH /api/v1/admin/reports/{id}` supports optional `reply` string payload. When provided, appends `\n\n[Admin Reply]: <text>` to `report.details` and emits an audit record with `reply: True`.
- **ADR-015 Flexible Admin Report Querying & Validation Relaxation.**
  1. In `GET /api/v1/admin/reports`, changed `status` from rigid `Literal["open", "resolved", "dismissed"]` to `str | None`. Values like `"all"`, `"any"`, or `"*"` bypass filtering, eliminating `422 Unprocessable Entity` validation errors.
  2. Added `email` and `q` substring filters to isolate conversations by student email or search message content.
- **ADR-016 Dedicated 1-on-1 Support Chat Engine (`chat_conversations` + `chat_messages`).**
  Replaced report-based ticketing hacks (`[Admin Reply]:` string splitting in `reports`) with dedicated PostgreSQL tables via Alembic migration `0008_support_chat.py` (with Supabase RLS enabled & automatic historical backfill by email):
  1. **Zero Duplicate Chats (`guest_key UNIQUE`):** `app/services/chat.py` resolves identities using `email:<lower>` (preferred) or anonymous browser `guest:<uuid>`. If an anonymous guest subsequently provides an email matching an existing conversation, messages automatically merge into one thread and remove the orphan shell.
  2. **Pure Chat Messaging Without Tickets:** Eliminated `open`/`resolved` ticket state from live chats. Unread visibility uses explicit integer counters `unread_by_admin` and `unread_by_guest` updated atomically on message send/read.
  3. **Unified Intake:** `POST /api/v1/contact` delegates directly to `append_guest_message`, ensuring `/contact` page form submissions appear smoothly inside the same 1-on-1 chat inbox.

- **2026-11-14 SEO evidence follow-up:** Exact reviewed JEE booklet question matches establish six dates; three reviewed subject banks are practice material. Leave eight Army/one RTU year warnings until evidence exists. Add admin-only Google URL Inspection for individual tracked URLs; map only known verdicts, preserve status on unavailable/API errors, rate-limit and audit checks. No automatic bulk inspection or indexing requests. Search Console is confirmed unconfigured; see `docs/SEO-REPAIR.md` and the applied reports. These changes supersede older statements that all 18 records are unverifiable.

