# Schema Registry (notes-and-papers-backend-repo)

All tables live in the PostgreSQL database hosted on Supabase and managed via SQLAlchemy declarative models (`app/db/models.py`) and Alembic migrations (`app/db/migrations/`).

---

## 1. PostgreSQL ENUM Types

| Enum Name | Values | Used In |
|---|---|---|
| `rights_status` | `'owned'`, `'permitted'`, `'link_only'`, `'unknown'` | `sources.rights_status`, `papers.rights_status` |
| `paper_status` | `'pending_review'`, `'published'`, `'unpublished'`, `'rejected'` | `papers.status`, `notes.status` |
| `user_role` | `'user'`, `'moderator'`, `'admin'` | `profiles.role` |
| `run_status` | `'queued'`, `'running'`, `'succeeded'`, `'partial'`, `'failed'`, `'cancelled'` | `crawl_runs.status`, `jobs.status` |
| `scheme_kind` | `'annual'`, `'semester'` | `courses.scheme` |
| `term_kind` | `'part'`, `'semester'`, `'year'` | `terms.kind` |

---

## 2. Table Definitions

### `universities`
Higher education institutions (e.g. University of Rajasthan).
- `id` (UUID, PK, default `gen_random_uuid()`)
- `name` (Text, NOT NULL)
- `slug` (Text, NOT NULL, UNIQUE)
- `website` (Text, nullable)
- `description` (Text, nullable)
- `created_at` (TIMESTAMPTZ, default `now()`)
- **Relationships:** `courses` (1:N)

### `courses`
Academic programs/degrees (e.g. BA, BSc, BCom, MA, MSc, BTech).
- `id` (UUID, PK)
- `university_id` (UUID, FK -> `universities.id`, NOT NULL)
- `name` (Text, NOT NULL)
- `slug` (Text, NOT NULL) — *Unique with (`university_id`, `slug`)*
- `level` (Text, nullable: "UG", "PG", "Diploma")
- `scheme` (ENUM `scheme_kind`, nullable)
- `description` (Text, nullable)
- `aliases` (ARRAY(Text), default `'{}'`)
- **Relationships:** `university` (N:1), `terms` (1:N)

### `terms`
Subdivisions of a course (e.g. "Part 1", "Semester 3", "Final Year").
- `id` (UUID, PK)
- `course_id` (UUID, FK -> `courses.id`, NOT NULL)
- `kind` (ENUM `term_kind`, NOT NULL)
- `number` (Integer, NOT NULL)
- `slug` (Text, NOT NULL) — *Unique with (`course_id`, `slug`)*
- **Relationships:** `course` (N:1)

### `subjects`
Individual subjects/curriculum units.
- `id` (UUID, PK)
- `term_id` (UUID, FK -> `terms.id`, NOT NULL)
- `name` (Text, NOT NULL)
- `slug` (Text, NOT NULL) — *Unique with (`term_id`, `slug`)*
- `paper_code` (Text, nullable)
- `aliases` (ARRAY(Text), default `'{}'`)
- **Relationships:** `term` (N:1)

### `exams`
Competitive examinations, secondary school education boards, or external testing organizations.
- `id` (UUID, PK)
- `slug` (Text, NOT NULL, UNIQUE)
- `name` (Text, NOT NULL)
- `kind` (Text, default `'exam'`) — **Categorization:**
  - `'exam'`: National/state competitive & entrance exams (SBI PO, SSC CGL, JEE, NEET, REET, UPSC, etc.).
  - `'board'`: Secondary & higher secondary school boards (CBSE, RBSE, ICSE, UP Board, etc.).
  - `'university'`: Sister university collections outside the main course hierarchy.
- `source_url` (Text, nullable)
- `description` (Text, nullable)
- `aliases` (ARRAY(Text), default `'{}'`)
- `created_at` (TIMESTAMPTZ, default `now()`)

### `sources`
Scraper adapter configurations.
- `id` (UUID, PK)
- `name` (Text, NOT NULL)
- `adapter` (Text, NOT NULL: `uoronline`, `rtuonline`, `pyqonline`)
- `base_url` (Text, NOT NULL)
- `enabled` (Boolean, default `false`)
- `rights_status` (ENUM `rights_status`, default `'unknown'`)
- `respect_robots` (Boolean, default `true`)
- `permission_note` (Text, nullable)
- `schedule_cron` (Text, default `'0 2 * * *'`)
- `rate_per_sec` (Numeric, default `2.0`)
- `config` (JSONB, default `'{}'`)
- `last_run_at` (TIMESTAMPTZ, nullable)

### `files`
Deduplicated binary PDF storage records.
- `id` (UUID, PK)
- `sha256` (Text, NOT NULL, UNIQUE)
- `r2_key` (Text, NOT NULL) — Backblaze B2 S3 storage key path.
- `size_bytes` (BigInteger, nullable)
- `pages` (Integer, nullable)
- `mime` (Text, default `'application/pdf'`)
- `thumbnail_key` (Text, nullable)
- `text_extracted` (Boolean, default `false`)
- `backup_telegram_file_id` (Text, nullable) — Telegram bot document file identifier.
- `backup_telegram_message_id` (BigInteger, nullable) — Telegram backup message sequence ID.
- `backup_drive_file_id` (Text, nullable) — Optional Google Drive file ID.
- `needs_covers` (Boolean, default `false`) — When true, front/back branding covers are dynamically prepended upon download to conserve Backblaze B2 storage footprint.
- `in_new_bucket` (Boolean, NOT NULL, default `false`) — migration `0009`. True when the finished PDF (with covers) is also stored in the NEW Backblaze bucket under the same `r2_key`; such papers are served from it first. `sha256` always remains the hash of the ORIGINAL file.

### `papers`
Core repository of question papers, solutions, and syllabi.
- `id` (UUID, PK)
- `subject_id` (UUID, FK -> `subjects.id`, nullable)
- `course_id` (UUID, FK -> `courses.id`, nullable)
- `term_id` (UUID, FK -> `terms.id`, nullable)
- `exam_id` (UUID, FK -> `exams.id`, nullable)
- `section` (Text, nullable: e.g. "Main", "Back / Re-evaluation")
- `language` (Text, nullable: "en", "hi")
- `exam_date` (Date, nullable)
- `tags` (ARRAY(Text), default `'{}'`)
- `source_id` (UUID, FK -> `sources.id`, nullable)
- `source_url` (Text, NOT NULL)
- `original_pdf_url` (Text, nullable)
- `file_id` (UUID, FK -> `files.id`, nullable)
- `title` (Text, NOT NULL)
- `slug` (Text, NOT NULL, UNIQUE)
- `year` (Integer, nullable: e.g. 2023, 2024)
- `session` (Text, nullable: "Dec 2023", "May 2024")
- `paper_code` (Text, nullable)
- `kind` (Text, default `'question_paper'`) — *Check: `kind in ('question_paper','solution','syllabus','notes','mock_test','answer_key')`*
- `rights_status` (ENUM `rights_status`, default `'unknown'`)
- `status` (ENUM `paper_status`, default `'pending_review'`)
- `confidence` (Numeric, nullable)
- `content_text` (Text, nullable: extracted OCR text)
- `meta_title` (Text, nullable)
- `meta_description` (Text, nullable)
- `meta_keywords` (ARRAY(Text), default `'{}'`)
- `source_hash` (Text, nullable)
- `download_count` (Integer, default `0`) ? legacy column cleared by migration `0013`. The application does not read or update it.
- `view_count` (Integer, default `0`)
- `published_at` (TIMESTAMPTZ, nullable)
- `missing_from_source` (Boolean, default `false`) — **Safety directive:** Flagged true if absent during a crawl, never hard-deleted.
- `branded_at` (TIMESTAMPTZ, nullable)
- `brand_info` (JSONB, nullable: details of removed watermark bounding boxes)
- `created_at` (TIMESTAMPTZ, default `now()`)
- `updated_at` (TIMESTAMPTZ, default `now()`, auto-updated)
- `search_vector` (TSVECTOR, persisted computed column):
  `setweight(to_tsvector('simple', coalesce(title,'')),'A') || setweight(to_tsvector('simple', coalesce(content_text,'')),'C')`
- **Constraints:** UNIQUE(`source_id`, `source_url`)
- **Relationships:** `subject`, `course`, `term`, `exam`, `source`, `file`

### `paper_listings`
Many-to-many cross-listings (e.g. a shared mathematics paper belonging to both BA and BSc).
- `id` (BigInteger, PK, autoincrement)
- `paper_id` (UUID, FK -> `papers.id` ON DELETE CASCADE)
- `course_id` (UUID, FK -> `courses.id`, nullable)
- `exam_id` (UUID, FK -> `exams.id`, nullable)
- `term_id` (UUID, FK -> `terms.id`, nullable)
- `subject_id` (UUID, FK -> `subjects.id`, nullable)
- `section` (Text, default `''`)
- `position` (Integer, default `0`)

### `events`
Client telemetry and event log.
- `id` (BigInteger, PK, autoincrement)
- `type` (Text, NOT NULL, e.g. `page_view`, `search`, `resource_view`). Migration `0013` removes download-related events and download page views.
- `path` (Text, nullable)
- `paper_id` (UUID, nullable)
- `user_id` (UUID, nullable)
- `query` (Text, nullable)
- `meta` (JSONB, nullable)
- `session_id` (Text, nullable)
- `created_at` (TIMESTAMPTZ, default `now()`)

### `profiles`
Registered user accounts.
- `id` (UUID, PK)
- `display_name` (Text, nullable)
- `email` (Text, nullable)
- `password_hash` (Text, nullable)
- `avatar` (Text, nullable)
- `phone` (Text, nullable)
- `college` (Text, nullable)
- `state` (Text, nullable)
- `city` (Text, nullable)
- `course` (Text, nullable)
- `role` (ENUM `user_role`, default `'user'`)
- `is_banned` (Boolean, default `false`)
- `created_at` (TIMESTAMPTZ, default `now()`)

### `bookmarks`
User saved papers.
- `user_id` (UUID, PK)
- `paper_id` (UUID, FK -> `papers.id`, PK)
- `created_at` (TIMESTAMPTZ, default `now()`)

### `downloads`
Legacy schema retained for compatibility. Migration `0013` clears this table, and the application no longer writes to it.
- `id` (BigInteger, PK, autoincrement)
- `user_id` (UUID, nullable)
- `paper_id` (UUID, FK -> `papers.id`)
- `created_at` (TIMESTAMPTZ, default `now()`)
- `ip_hash` (Text, nullable: anonymized hash for analytics)

### `reports`
User issue submissions, support chat inquiries, and copyright takedown requests.
- `id` (UUID, PK)
- `paper_id` (UUID, FK -> `papers.id`, nullable)
- `reason` (Text, nullable: `broken_link`, `wrong_subject`, `copyright_infringement`, `poor_quality`, `support_chat`, `contact`)
- `details` (Text, nullable: user inquiry text and appended `\n\n[Admin Reply]: <text>` threads)
- `email` (Text, nullable)
- `status` (Text, default `'open'`: `open`, `resolved`, `dismissed`)
- `created_at` (TIMESTAMPTZ, default `now()`)

### Pydantic Schemas (Support & Reports)
- `ContactIn`: `{name: str (2..80), email: EmailStr, message: str (1..1000), reason: str | None = 'support_chat'}`
- `UserSupportMessage`: `{id: UUID, reason: str, details: str, status: str, created_at: datetime}`
- `ReportPatch`: `{status: Literal['open', 'resolved', 'dismissed'], unpublish_paper: bool = False, reply: str | None = None}`

### `chat_conversations`
Single 1-on-1 support chat thread per unique user/guest (`UNIQUE` on `guest_key`).
- `id` (UUID, PK)
- `guest_key` (Text, NOT NULL, UNIQUE: `'email:<lower>'` or `'guest:<uuid>'`)
- `guest_name` (Text, nullable)
- `guest_email` (Text, nullable)
- `unread_by_admin` (Integer, default `0`)
- `unread_by_guest` (Integer, default `0`)
- `last_message_text` (Text, nullable)
- `last_message_sender` (Text, nullable: `'guest'` or `'admin'`)
- `last_message_at` (TIMESTAMPTZ, default `now()`)
- `created_at` (TIMESTAMPTZ, default `now()`)

### `chat_messages`
Individual chronological messages belonging to a `ChatConversation`.
- `id` (UUID, PK)
- `conversation_id` (UUID, FK -> `chat_conversations.id` ON DELETE CASCADE)
- `sender` (Text, NOT NULL: `'guest'` or `'admin'`)
- `text` (Text, NOT NULL)
- `created_at` (TIMESTAMPTZ, default `now()`)

### Pydantic Schemas (1-on-1 Chat)
- `ChatMessageOut` / `AdminChatMessageOut`: `{id: UUID, sender: Literal['guest', 'admin'], text: str, created_at: datetime}`
- `GuestChatStateOut`: `{conversation_id: UUID | None, guest_name: str | None, guest_email: str | None, unread_by_guest: int, messages: list[ChatMessageOut]}`
- `GuestSendMessageIn`: `{guest_id: str | None, name: str | None, email: str | None, text: str (1..2000)}`
- `AdminChatSummaryOut`: `{id: UUID, guest_key: str, guest_name: str | None, guest_email: str | None, unread_by_admin: int, last_message_text: str | None, last_message_sender: str | None, last_message_at: datetime, created_at: datetime}`
- `AdminChatDetailOut`: Extends `AdminChatSummaryOut` with `messages: list[AdminChatMessageOut]`
- `AdminChatUnreadCountOut`: `{unread_conversations: int, unread_messages: int}`

### `crawl_runs`
Scraper execution audit.
- `id` (UUID, PK)
- `source_id` (UUID, FK -> `sources.id`)
- `status` (ENUM `run_status`, default `'queued'`)
- `trigger` (Text, default `'schedule'`)
- `started_at` (TIMESTAMPTZ, nullable)
- `finished_at` (TIMESTAMPTZ, nullable)
- `pages_crawled` (Integer, default 0)
- `new_count` (Integer, default 0)
- `changed_count` (Integer, default 0)
- `removed_count` (Integer, default 0)
- `failed_count` (Integer, default 0)
- `bytes_stored` (BigInteger, default 0)
- `error` (Text, nullable)
- `log` (JSONB, default `'[]'`)
- `created_at` (TIMESTAMPTZ, default `now()`)

### `settings`
Key-value application configuration.
- `key` (Text, PK)
- `value` (JSONB, nullable)

### `audit_log`
Administrative changes log.
- `id` (BigInteger, PK, autoincrement)
- `actor_id` (UUID, nullable)
- `action` (Text, NOT NULL)
- `entity` (Text, nullable)
- `entity_id` (Text, nullable)
- `diff` (JSONB, nullable)
- `created_at` (TIMESTAMPTZ, default `now()`)


---

## Note: `paper_content` and `settings.seo_protected_slugs` (2026-12-30)

- `paper_content.content` (JSONB) keys: `about`, `pattern`, `topics[]`, `tips[]`, `faqs[{q,a}]`, `questions[{q,marks,a}]`. `questions` is absent on older rows until `paper-articles --refresh` runs.
- `settings` key `seo_protected_slugs` (JSON array of paper slugs) lists pages that must never be noindexed and are always in the sitemap.
