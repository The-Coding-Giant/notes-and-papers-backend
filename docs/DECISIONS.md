# Decisions

Where docs/projectflow.md was ambiguous, the simplest option that fits it was chosen and recorded here.

* **D-1 Repository split.** The spec's monorepo (`apps/api`, `apps/web`) became two repos. This repo is the former
  `apps/api` at the root, so the CLI is `python -m app.cli` and Alembic lives in `app/db/migrations`. The original
  scripts removed once their logic was ported to `pipeline/adapters/generic_site.py`.
* **D-2 Schema.** Alembic migration `0001` executes the spec's DDL verbatim plus these additions:
  `papers.missing_from_source`, `papers.created_at/updated_at`, `profiles.is_banned`, `crawl_runs.created_at`,
  a `slug_redirects` table (spec section 10), extra indexes, and a **unique partial index
  `crawl_runs_one_running (source_id) where status='running'`** so the database itself guarantees one running crawl per source.
  RLS policies are created only when Supabase's `auth.uid()` exists, so plain Postgres (local, CI) is unaffected.
* **D-3 Response shapes.** The frontend proposed them (`src/lib/api/types.ts`); `app/schemas/public.py` implements them.
  Hierarchy endpoints only list terms and subjects that have at least one *published* paper, so no thin pages are linked.
* **D-4 Seed defaults.** Course schemes and term counts (BA/BSc/BCom/BCA/BBA: annual Part 1-3, BEd: 2, BA BEd/BSc BEd: 4,
  MA/MSc/MCom: 2, MBA: semester 1-4, LLB: semester 1-6) are guesses an admin can edit. Missing terms are created on demand
  when a course is recognised.
* **D-5 Normalizer.** Rules only, no ML. `confidence` = share of {course, term, subject, year} resolved; the auto-publish
  threshold is the `auto_publish_confidence` setting (default 0.8, so effectively all four). Consecutive numbers between the
  subject and the year are the paper code (`optics-1170-3` -> `1170-3`). "1st year" means Part 1 for annual courses and is left
  unresolved for semester courses. Re-processing an existing paper never changes its classification, slug or status, so admin
  edits and takedowns survive a re-crawl.
* **D-6 Source defaults.** `uoronline`/`pyqonline` are seeded `enabled=false, respect_robots=true, rights_status=link_only`.
  `uniraj` is seeded disabled and refuses to run until `paper_url_regex` is set in `sources.config`: its page structure has
  to be inspected by a person first.
* **D-7 Run safety.** Discovery failure aborts before any write. Each paper commits in its own transaction. If discovery
  returns under half of the previous run's count (setting `anomaly_drop_ratio`) the run is `partial`, alerts, and does not flag
  anything missing. A `running` row older than 2 hours is marked failed and replaced.
* **D-8 Search.** Postgres only: prefix `tsquery` + `pg_trgm word_similarity` for words of 5+ letters (typos). Filler words
  ("question papers", "Rajasthan University") are dropped; "1st year" / "part 2" / "sem 3" / a year become filters.
  `SearchBackend` is the seam for Typesense/Meilisearch.
* **D-9 Storage.** Backblaze B2 (S3 API) through boto3 (in `asyncio.to_thread`); a local folder when it is not configured (dev/tests only). Switched from Cloudflare R2 because R2 needs a payment card. The `files.r2_key` column keeps its name.
  Thumbnails/OCR need poppler and Tesseract, which exist only in the GitHub Actions job, so the Render image skips them.
* **D-10 Rate limiting** is in memory per IP, correct for the single free Render instance. Move to Redis/Upstash before scaling out.
* **D-11 Run now.** The admin endpoint inserts the `crawl_runs` (queued) and `jobs` rows, then dispatches `daily-crawl.yml`
  with inputs `source_id`, `run_id`, `force`; the pipeline adopts that row (`--run-id`). The workflow needs the extra `run_id`
  input the spec's input list did not mention.
* **D-12 Search Console `indexed`.** Only `true` when impressions > 0 (proof it is served). "Not indexed" cannot be proven
  without the URL Inspection API, so absence is left `NULL`.
* **D-13 Not built yet:** Cloudflare Turnstile and Sentry (phase 4), Telegram backup of files, `pg_dump` backup workflow.
* **D-14 Local login.** `DEV_AUTH` mints Supabase-shaped HS256 tokens so the full site (student and admin areas) works
  without a Supabase project; the rest of the API verifies them through the normal path. Refused in production.
* **D-15 Notes** are `notes` rows created by uploads with `kind=notes`, moderated like papers and listed at `/notes`.
  Free-text subject names from uploads create a subject that stays invisible until a paper in it is published.
* **D-16 Preview vs download.** `?inline=true` serves the file inline and is not counted; only real downloads increment
  `download_count` and write `downloads`.
* **D-17 Ports.** The site uses 3010 locally (3000 is often taken); CORS allows 3010 and 3000 outside production.
* **D-18 Link-only mode (`STORE_FILES=false`, the default).** Nothing is downloaded, OCR'd or stored. Every paper is recorded as
  `link_only`, its download button 302-redirects to the original URL, uploads answer 503 and the site shows "Uploads are paused"
  (`GET /features`). Trade-off: no extracted text, so paper pages have no text excerpt and search matches titles and metadata only.
  Link-only pages stay indexable (metadata pages are the product) and the SEO check does not flag them as thin. Switch to
  `STORE_FILES=true` and configure R2 to store files again; existing papers keep their rights status.
* **D-19 Tokens are verified by their own algorithm:** HS256 with `SUPABASE_JWT_SECRET` (also the local dev tokens), RS256/ES256
  through the project's JWKS. Both can be accepted at once, so dev login and real Supabase login coexist locally.
* **D-20 Database URLs are normalised:** passwords containing `@ : / #` are percent-encoded automatically (a raw `@` in a pasted
  password made the host unparseable). `NEXT_PUBLIC_SUPABASE_URL` is accepted as `SUPABASE_URL`.
* **D-21 No automated tests.** The pytest suite was removed on request; `ruff check app` is the only CI step. Use `python -m app.cli check` for setup problems.
