# API Registry (notes-and-papers-backend-repo)

All endpoints are mounted under `/api/v1` (except root health probes `/health` and `/healthz`). Authenticated calls pass `Authorization: Bearer <token>`.

---

## 1. System & Health Probes

| Method | Path | Auth | Rate Limit | Description |
|---|---|---|---|---|
| `GET, HEAD` | `/health` / `/healthz` | Public | None | Fast liveness probe (no DB call, keeps hosts awake). Returns `{"status":"ok"}`. |
| `GET, HEAD` | `/health/ready` | Public | None | Readiness probe. Executes `SELECT 1` on PostgreSQL. Returns `{"status":"ok","database":"ok"}` or 503. |
| `GET` | `/api/v1/features` | Public | None | Returns active backend features: `{store_files, dev_auth, uploads_enabled, auth_enabled}`. |
| `GET` | `/api/v1/stats` | Public | None | Platform-wide totals: paper count, subject count, university count, file count. |

---

## 2. Public Catalog & Search API

| Method | Path | Auth | Params / Body | Response / Description |
|---|---|---|---|---|
| `GET` | `/api/v1/universities` | Public | - | `list[UniversityListItem]` with slug, name, course count. |
| `GET` | `/api/v1/universities/{slug}` | Public | `slug` | `UniversityDetail` with nested courses and metadata. |
| `GET` | `/api/v1/courses/{university}/{course}` | Public | `university`, `course` | `CourseDetail` with scheme, level, and associated terms. |
| `GET` | `/api/v1/terms/{university}/{course}/{term}` | Public | Path slugs | `TermDetail` with term number, kind, and subjects. |
| `GET` | `/api/v1/subjects/{university}/{course}/{term}/{subject}` | Public | Path slugs | `SubjectDetail` with paper list and subject aliases. |
| `GET` | `/api/v1/catalog` | Public | - | `list[CatalogCourse]` full hierarchy tree for client navigation. |
| `GET` | `/api/v1/exams` | Public | `?kind=board\|exam\|university` | `list[ExamSummary]` returns competitive exams, school boards, or sister sites. |
| `GET` | `/api/v1/exams/{slug}` | Public | `slug` | `ExamDetail` with exam description, source URL, and papers. |
| `GET` | `/api/v1/papers` | Public | `course`, `term`, `subject`, `exam`, `year`, `kind`, `sort`, `page`, `page_size` | `Paginated[PaperSummary]` filterable by taxonomy. |
| `GET` | `/api/v1/papers/{slug}` | Public | `slug` | `PaperDetail` with file size, pages, subject, terms, source info. |
| `GET` | `/api/v1/papers/{slug}/download` | Public | `slug`, `?inline=true` (30 req/min) | Returns 302 to a presigned B2 URL (new bucket first for top papers, then old) or streams the branded PDF (Telegram fallback / build). Signed-out callers need header `X-Free-Download: <REVALIDATE_SECRET>` (the website's 2 free downloads). |
| `GET` | `/api/v1/redirects/{entity}/{slug}` | Public | `entity`, `slug` | Looks up 301 redirects for modified or canonicalized slugs. |
| `GET` | `/api/v1/search` | Public | `q`, `university`, `course`, `subject`, `exam`, `year`, `page` (60 req/min) | `SearchResponse` containing `items`, `facets`, and `suggestions`. |
| `GET` | `/api/v1/notes` | Public | `subject`, `page`, `page_size` | `Paginated[NoteSummary]` student-uploaded study notes. |
| `GET` | `/api/v1/notes/{slug}` | Public | `slug` | `NoteSummary` single note details. |
| `GET` | `/api/v1/notes/{slug}/download` | Public | `slug` (30 req/min) | Presigned download link for student note PDF. |
| `POST` | `/api/v1/contact` | Public | `{name, email, message, reason?}` (30 req/hr) | `ReportOut` routes contact message into 1-on-1 support chat (`chat_conversations`). |
| `GET` | `/api/v1/contact/my` | Public | `?email=` (60 req/hr) | `list[UserSupportMessage]` returns chat messages formatted cleanly for compatibility. |
| `GET` | `/api/v1/chat` | Public | `?guest_id=&email=&mark_read=` (240 req/min) | `GuestChatStateOut` returns the single 1-on-1 conversation for this guest/user. |
| `POST` | `/api/v1/chat/messages` | Public | `{guest_id?, name?, email?, text}` (60 req/min) | `GuestChatStateOut` appends guest message to their single conversation and increments `unread_by_admin`. |
| `POST` | `/api/v1/chat/read` | Public | `?guest_id=&email=` (120 req/min) | Clears `unread_by_guest` counter for this conversation. |
| `GET` | `/api/v1/seo/sitemap/{type}` | Public | `type` (`courses`\|`papers`\|`subjects`\|`exams`), `page` | `SitemapPage` list of URLs with `lastmod` timestamps for XML sitemaps. |
| `POST` | `/api/v1/events` | Public | `{type, path, paper_id, query, session_id, meta}` (120 req/min) | Ingests client analytics events (fire-and-forget). Discards retired download event types and views of paper download URLs. |
| `POST` | `/api/v1/events/batch` | Public | `{events: [...]}` max 50 (60 req/min) | Several analytics events in one request; both routes only enqueue, a background task writes them every 5 s. |

---

## 3. Authentication & User API

| Method | Path | Auth | Params / Body | Description |
|---|---|---|---|---|
| `POST` | `/api/v1/auth/register` | Public | `{email, password, display_name}` (10 req/hr) | Creates profile, returns `{access_token, refresh_token, token_type}`. |
| `POST` | `/api/v1/auth/login` | Public | `{email, password}` (10 req/min) | Validates credentials, returns JWT access and refresh tokens. |
| `POST` | `/api/v1/auth/refresh` | Public | `{refresh_token}` (60 req/min) | Issues a new access token using a valid refresh token. |
| `POST` | `/api/v1/auth/logout` | Authenticated | `{refresh_token}` | Revokes the refresh token in the database. |
| `POST` | `/api/v1/dev/login` | Public (Dev only) | `{email, role}` | Generates local JWT without Supabase. Disabled in production. |
| `GET` | `/api/v1/me` | Authenticated | - | Current user profile, role (`user`\|`moderator`\|`admin`). |
| `PATCH` | `/api/v1/me` | Authenticated | `{display_name, college, course, state, city}` | Updates current user profile details. |
| `GET` | `/api/v1/me/bookmarks` | Authenticated | `page`, `page_size` | `Paginated[PaperSummary]` of saved papers. |
| `POST` | `/api/v1/me/bookmarks` | Authenticated | `{paper_slug}` | Adds paper to user's saved list. |
| `DELETE` | `/api/v1/me/bookmarks/{slug}` | Authenticated | `slug` | Removes paper from user's saved list. |
| `POST` | `/api/v1/uploads/presign` | Authenticated | `{filename, size_bytes, mime}` (20 req/hr) | Obtains direct S3 upload URL for user submission. |
| `POST` | `/api/v1/uploads/complete` | Authenticated | `{key, title, subject_id, exam_id, year, kind}` | Submits uploaded paper into `pending_review` state. |

---

## 4. Admin Management API (`/api/v1/admin`)

*All admin routes require `moderator` or `admin` role.*

| Method | Path | Min Role | Description |
|---|---|---|---|
| `GET` | `/review-queue` | Moderator | Paginated list of papers in `pending_review` status. |
| `GET` | `/uploads` | Moderator | User-uploaded papers awaiting review. |
| `GET` | `/papers` | Moderator | Searchable, paginated table of all papers in system. |
| `GET` | `/papers/{id}` | Moderator | Full internal paper record with OCR text and source metadata. |
| `GET` | `/papers/{id}/file` | Moderator | Direct PDF stream for moderation preview. |
| `PATCH` | `/papers/{id}` | Moderator | Edit paper title, year, session, course, subject, exam, status. |
| `POST` | `/papers/{id}/publish` | Moderator | Sets paper status to `published` and triggers ISR revalidation. |
| `POST` | `/papers/{id}/unpublish` | Moderator | Sets paper status to `unpublished`. |
| `POST` | `/papers/{id}/reject` | Moderator | Sets paper status to `rejected`. |
| `POST` | `/papers/bulk` | Admin | Bulk status updates: `publish`, `unpublish`, `reject`, `tag`. |
| `POST` | `/papers/{id}/merge` | Admin | Merges duplicate paper into target paper, updating listings. |
| `GET` | `/reports` | Moderator | List paper bug reports and copyright takedowns. Queryable by `status`, `email`, `q`, `page`, `size`. |
| `PATCH` | `/reports/{id}` | Moderator | Update report status (`open`, `resolved`, `dismissed`) and optional `reply` message. |
| `GET` | `/chats` | Moderator | List unique 1-on-1 support conversations (`AdminChatSummaryOut`), sorted by `last_message_at DESC`. |
| `GET` | `/chats/unread` | Moderator | Lightweight unread counters (`unread_conversations`, `unread_messages`) for admin sidebar badge. |
| `GET` | `/chats/{id}` | Moderator | Load chronological messages for one conversation and auto-clear `unread_by_admin`. |
| `POST` | `/chats/{id}/messages` | Moderator | Reply `{text}` into conversation; clears `unread_by_admin` and increments `unread_by_guest`. |
| `POST` | `/chats/{id}/read` | Moderator | Mark conversation as read by admin (`unread_by_admin = 0`). |
| `DELETE` | `/chats/{id}` | Moderator | Delete a conversation and cascade-remove its messages. |
| `GET` | `/sources` | Admin | List registered scraper adapters and schedule configurations. |
| `POST` | `/sources` | Admin | Register new scraper source. |
| `PATCH` | `/sources/{id}` | Admin | Enable/disable source, adjust rate limits and schedules. |
| `POST` | `/sources/{id}/run` | Admin | Manually queues or starts crawler run immediately. |
| `POST` | `/sources/{id}/test` | Admin | Dry-run crawler against source without persisting files. |
| `GET` | `/runs` | Admin | History of crawler execution runs (`CrawlRun`). |
| `GET` | `/runs/{id}` | Admin | Run diagnostics: items added, changed, errors, full log. |
| `GET` | `/courses`, `PATCH /courses/{id}` | Admin | Manage course entries and scheme types. |
| `GET` | `/subjects`, `POST /subjects`, `PATCH /subjects/{id}` | Admin | Manage subject entries, codes, and term mappings. |
| `GET` | `/overview` | Admin | High-level statistics on papers, users, crawl health. |
| `GET` | `/insights/searches` | Admin | Top search queries and trending terms. |
| `GET` | `/insights/no-results` | Admin | Search queries that returned 0 results (unmet demand). |
| `GET` | `/insights/downloads` | Admin | Retired analytics endpoint. Returns an empty array for older clients. |
| `GET` | `/seo/overview`, `/seo/pages`, `/seo/issues` | Admin | Google Search Console sync data and indexing errors. |
| `GET` | `/users`, `PATCH /users/{id}` | Admin | User role management (`user`, `moderator`, `admin`, ban). |
| `GET` | `/settings`, `PUT /settings` | Admin | Read and update system settings JSON key-values. |
| `GET` | `/audit-log` | Admin | Audit trail of administrative modifications. |
| `GET, POST, DELETE` | `/covers/{which}` | Admin | Upload or remove custom branding front/back PDF covers. |

---

## 5. Operations & Automation API (`/api/v1/admin`)

| Method | Path | Min Role | Description |
|---|---|---|---|
| `GET` | `/analytics` | Admin | Aggregate time-series analytics for views and searches. The retired download rankings and funnel are empty for older clients. |
| `GET` | `/branding` | Admin | Status of PDF watermark replacement and cover stamping. |
| `POST` | `/branding` | Admin | Dispatches background batch worker to brand unbranded PDFs. |
| `POST` | `/imports` | Admin | Starts async import from local disk or archive. |
| `GET` | `/system` | Admin | Diagnostic probe of DB latency, Backblaze B2, Telegram bot, OCR engine. |
| `POST` | `/system/test/{what}` | Admin | Triggers test probe for `storage`, `telegram`, `email`, `revalidate`. |
| `GET` | `/sync` | Admin | Returns status of the daily sync jobs. |
| `POST` | `/sync` | Admin | Starts in-process daily sync job on the backend server (reaps stale jobs first). |
| `POST` | `/sync/dispatch` | Admin | Dispatches the `daily-sync.yml` cron workflow directly on GitHub Actions via REST API. |


---

## 6. Internal API (`/api/v1/internal`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/revalidate` | `internal_api_token` | Invokes Next.js frontend on-demand tag revalidation. |
| `POST` | `/indexnow` | `internal_api_token` | Submits modified paper URLs to Bing / Yandex via IndexNow API. |
- **SEO follow-up:** `POST /api/v1/admin/seo/inspect {url}` requires admin and configured Search Console, accepts only a tracked URL, returns `{checked,url,indexed,verdict,coverage,last_crawl}`. Known verdicts audited; errors preserve status. See `docs/API.md`.
