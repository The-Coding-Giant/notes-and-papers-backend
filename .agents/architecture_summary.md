# Architecture Summary (notes-and-papers-backend-repo)

## 1. System Overview
The backend is a high-performance Python 3.12+ FastAPI application paired with an async PostgreSQL database (Supabase pooler) and Backblaze B2 object storage. It serves two distinct purposes:
1. **Public & Admin REST API:** Provides data and authenticated services to the Next.js frontend (`notes-and-papers-frontend-repo`).
2. **Automated Content Pipeline:** Crawls, extracts, brands (watermark removal + cover page stamping), backs up, and indexes previous-year university and competitive examination papers.

```
                           +----------------------------------+
                           |   Next.js Frontend (Port 3010)   |
                           +-----------------+----------------+
                                             |
                                    REST API | (CORS / Bearer)
                                             v
                           +----------------------------------+
                           |    FastAPI Backend (Port 8000)   |
                           |   (Lifespan, Middleware, Auth)   |
                           +-----------------+----------------+
                                             |
             +-------------------------------+-------------------------------+
             |                               |                               |
             v                               v                               v
+------------------------+      +------------------------+      +------------------------+
| Supabase PostgreSQL    |      | Backblaze B2 (S3 API)  |      | Telegram / GDrive      |
| Session Pooler (:5432) |      | Primary PDF Storage    |      | Redundant Backup Store |
| Asyncpg Pool           |      | Presigned GET URLs     |      | Bot File ID Tracking   |
+------------------------+      +------------------------+      +------------------------+
             ^
             |
+------------+---------------------------------------------------------------+
| Pipeline & CLI (python -m app.cli)                                         |
| Scrapers (uor, rtu, pyqonline) -> Ingest -> OCR Watermark Stripping        |
| -> Branding Covers -> Deduplication (SHA256) -> Backblaze B2 / Telegram   |
+----------------------------------------------------------------------------+
```

## 2. Directory & Module Map

### `app/core/` — Infrastructure & Cross-Cutting
- `config.py`: `Settings` class using `pydantic-settings`. Parses `.env`, auto-formats credentials with `_quote_credentials`, converts PostgreSQL URLs to `postgresql+asyncpg://`, validates runtime parameters.
- `deps.py`: FastAPI dependency injection (`get_db`, `get_current_user`, `require_staff`, `require_admin`).
- `errors.py`: Custom exception hierarchy (`AppError`, `NotFoundError`, `ConflictError`, `RateLimitError`) and uniform JSON error handlers.
- `logging.py`: Structured context-aware logging with `RequestContextMiddleware` injecting `X-Request-ID`.
- `ratelimit.py`: In-memory sliding-window rate limiter per client IP.
- `security.py`: HS256 JWT encoding, token verification, and password hashing (`argon2`/`pbkdf2`).

### `app/db/` — Persistence Layer
- `session.py`: Async SQLAlchemy engine (`create_async_engine`) and session factory (`async_sessionmaker[AsyncSession]`) using `asyncpg`. Configured for connection pooling with Supabase pooler on port 5432.
- `models.py`: Declarative SQLAlchemy models covering universities, courses, terms, subjects, exams (with `kind='exam'|'board'|'university'`), papers, files, search logs, bookmarks, reports, and audit logs.
- `migrations/`: Alembic database version control scripts.

### `app/routers/` — HTTP API Layer
- `public.py`: Publicly accessible reads: `/universities`, `/courses`, `/terms`, `/subjects`, `/papers`, `/exams`, `/catalog`, `/search`, `/stats`, `/features`, `/redirects`, `/sitemap`.
- `auth.py`: Authentication endpoints: `/auth/register`, `/auth/login`, `/auth/refresh`, `/auth/logout`.
- `me.py`: User profile, personal bookmark collection and user paper upload flows (`/uploads/presign`, `/uploads/complete`).
- `admin.py`: Privileged management: paper review queue, bulk publish/unpublish/reject/merge, sources manager, crawler run history, subject editor, SEO inspection, user roles, system settings.
- `ops.py`: Operational tracking and background job management: client analytics events (excluding download activity), manual source imports, PDF batch branding triggers, diagnostic test suite, daily sync dispatches.
- `internal.py`: Internal webhook callbacks: Next.js on-demand ISR revalidation and IndexNow pinging.
- `dev.py`: Development-only authentication generator (`POST /dev/login`), hard-disabled when `ENVIRONMENT=production`.

### `app/pipeline/` & `app/pdf/` — Automation & Ingestion
- `adapters/`: Source scrapers with rate limiting and robot courtesy (uoronline, rtuonline, pyqonline).
- `runner.py`: Crawl execution lifecycle (`CrawlRun`), tracking pages crawled, new papers discovered, changed items, and errors.
- `download.py`: Asynchronous file retrieval with size checks (`max_pdf_mb`) and host allowlisting.
- `extract.py`: Metadata extraction (exam year, semester, course code, subject name) from scraped HTML and filenames.
- `normalize.py`: Slug generation, course deduplication, title formatting, and taxonomy resolution.
- `pdf/watermark.py` & `pdf/marks.py`: OCR-assisted detection of existing watermark stamps (via `rapidocr-onnxruntime`), removing addresses like `uoronline.com` or `rtuonline.com` and stamping site branding.
- `pdf/covers.py`: Prepends front cover (`Notes_and_Papers_Front.pdf`) and appends back cover (`Notes_and_Papers_Back.pdf`) dynamically or during ingestion.

### `app/services/` — External Integrations
- `storage.py`: Backblaze B2 S3 client wrapper for uploading PDFs, generating 60-second presigned download links, and checking file existence.
- `backups.py`: Uploads PDFs to a private Telegram channel as documents, storing `backup_telegram_file_id` and `backup_telegram_message_id` on the `File` model. Optional Google Drive backup.
- `search.py`: PostgreSQL full-text search (`tsvector` with title weight A and OCR content weight C), filter facets, and autocomplete suggestions.
- `notify.py`: Telegram alerts and Resend email alerts for admin notifications and error monitoring.
- `github.py`: Dispatches GitHub Actions daily sync workflow (`daily-crawl.yml`).
