# API reference

Base: `/api/v1`. Interactive docs at `/docs` (OpenAPI at `/openapi.json`). Errors always look like
`{"error": {"code", "message", "request_id", "details?"}}`. Lists are `{items, total, page, size}`.
Auth is `Authorization: Bearer <Supabase JWT>`. CORS allows only the site origin.

## Public (no auth)

| Method | Path | Notes |
|---|---|---|
| GET | `/universities`, `/universities/{slug}` | detail includes courses with published-paper counts |
| GET | `/courses/{university}/{course}` | terms (only those with published papers), year range |
| GET | `/terms/{university}/{course}/{term}` | subjects with counts and year ranges |
| GET | `/subjects/{university}/{course}/{term}/{subject}` | all papers, newest first |
| GET | `/papers` | `course, term, subject, year, kind, q, sort(latest|year|popular|relevance), page, size<=100` |
| GET | `/papers/{slug}` | detail + `related` (same term) + `other_years` (same subject) |
| GET | `/papers/{slug}/download` | 302 to a 5-minute signed URL (or streams in dev); `link_only` -> 302 to the original; counts the download; 30/min/IP |
| GET | `/search` | `q` + filters; returns `facets`, `suggestions`; logged to `search_logs` (not when `size=1`); 60/min/IP |
| POST | `/reports` | `{reason: broken|wrong|takedown|other, email, details<=500, paper_slug?}`; 5/hour/IP; takedown fires an alert |
| GET | `/seo/sitemap/{papers|subjects|courses|notes}?page=` | `{items:[{path,lastmod}], total_pages}`, 40,000 per page |
| GET | `/redirects/paper/{slug}` | `{new_slug}` after a slug rename, else 404 |
| GET | `/catalog` | every course with all its terms (ids), for the upload form |
| GET | `/notes`, `/notes/{slug}`, `/notes/{slug}/download` | published student notes (`?q=`, paging; `?inline=true` for preview) |
| POST | `/contact` | `{name, email, message<=500}`; lands in the reports inbox as reason `contact`; 5/hour/IP |
| GET | `/healthz` (root, no prefix) | no DB call |

Search understands: filler words are ignored (`question papers`, `Rajasthan University`...), `1st year` / `part 2` /
`sem 3` become term filters, a four-digit year filters by year, words of 5+ letters tolerate typos.

## Signed-in user

| Method | Path |
|---|---|
| GET | `/me` |
| GET / POST / DELETE | `/me/bookmarks` (`POST {paper_slug}` is idempotent; `DELETE /me/bookmarks/{slug}`) |
| GET | `/me/downloads` |
| POST | `/uploads/presign` -> `{key, upload_url, method:"PUT", headers, max_bytes}` (PDF only, <= 25 MB, 20/hour) |
| PUT | `/uploads/local?key=` dev-only upload target when Backblaze is not configured |
| POST | `/uploads/complete` `{key, title, subject_id? or term_id + subject_name?, year?, description?, kind}` -> a `pending_review` paper, or a note when `kind=notes` (PDF magic checked, deduped by SHA-256) |

## Admin / moderator (`/admin/...`)

Moderator or admin: `review-queue`, `uploads`, `notes` (list, publish/unpublish/reject, file preview), `papers` (list/get/patch/file/publish/unpublish/reject/bulk/merge), `reports`, `courses`/`subjects` (read).
Admin only: `overview`, `sources` (CRUD, `/run`, `/test`), `runs`, `courses`/`subjects` (write), `insights/{searches,no-results,downloads}`,
`seo/{overview,pages,issues}`, `users`, `settings`, `audit-log`.

Rules enforced by the API: enabling `uoronline`/`pyqonline` or turning `respect_robots` off needs
`permission_confirmed: true` and a `permission_note`; only admins change `rights_status`; a paper needs a subject before it can be
published; admins cannot demote or ban themselves. Every mutation writes `audit_log`; publish/unpublish/edit revalidate the site.

## Internal (`X-Internal-Token: $INTERNAL_API_TOKEN`)

`POST /internal/revalidate {tags, paths}`, `POST /internal/indexnow {paths}`.

## Cache tags sent to the frontend

`home`, `paper:{slug}`, `course:{course}`, `term:{course}/{term}`, `subject:{course}/{term}/{subject}` (must match `src/lib/api/public.ts` in the frontend).

## Local development only

`POST /dev/login {email, role}` returns `{access_token}`. Mounted only when `DEV_AUTH=true`, `ENVIRONMENT != production` and
`SUPABASE_JWT_SECRET` is set. `RATE_LIMITS_ENABLED=false` switches off per-IP limits for end-to-end runs.
