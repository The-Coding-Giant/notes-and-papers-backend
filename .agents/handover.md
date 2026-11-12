# Handover (2026-11-12, fifth pass)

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

