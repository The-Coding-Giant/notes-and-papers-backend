# Runbook

Where everything lives in production:

| Part | Where | Notes |
|---|---|---|
| Website (Next.js) | Cloudflare Workers | Already live. See `notes-and-papers-frontend-repo/docs/DEPLOY-CLOUDFLARE.md`. |
| API (this repo) | Render (Docker, `render.yaml`) | Runs migrations at start. |
| Database | Postgres: Neon, Supabase or Render | Any Postgres 15+. |
| Papers (PDFs) | Backblaze B2 | Private bucket, 60-second signed download links. |
| PDF backups | Telegram channel (+ optional Google Drive) | Insurance only, B2 serves the files. |

Check the whole setup any time: **Admin -> System status** (green/yellow/red list with "how to fix" and test buttons for
storage, Telegram, Drive and website refresh), or `python -m app.cli check` from a terminal.

## First-time setup (production)

1. **Database (Supabase).** New project -> set a database password -> Connect. Copy the **Session pooler** string (port 5432) for
   `DATABASE_URL` (migrations and the nightly job; the "Direct" string is IPv6-only and fails on GitHub runners) and the
   **Transaction pooler** string (port 6543) for `SUPABASE_DB_POOLER_URL` (the API). Replace `[YOUR-PASSWORD]` in both.
2. **Backblaze B2** (free 10 GB, no card needed for the free tier). Buckets -> create a **private** bucket -> Application
   Keys -> add a key (Read and Write; limiting it to that bucket is safest). Note the key id and the application key
   (shown once). Bucket name and S3 endpoint are optional when the key is limited to one bucket (they are looked up
   automatically); otherwise set `BACKBLAZE_BUCKET` and `BACKBLAZE_ENDPOINT` (the endpoint is on the bucket page, like
   `https://s3.eu-central-003.backblazeb2.com`). The in-browser PDF preview needs CORS on the bucket: Buckets -> your bucket
   -> CORS Rules -> allow `GET` from your website origin.
3. **Telegram backup.** In Telegram talk to @BotFather -> `/newbot` -> keep the token. Create a private channel, add the
   bot as an **administrator**, and get the channel id (looks like `-1001234567890`; send a message in the channel and
   open `https://api.telegram.org/bot<TOKEN>/getUpdates`).
4. **Render.** New -> Blueprint -> pick this repo (`render.yaml`). Fill the variables marked `sync:false`:

   | Variable | Value |
   |---|---|
   | `NEXT_PUBLIC_SITE_URL` | `https://notesandpapers.dpdns.org` (the live website; already in `render.yaml`) |
   | `BRAND_LINK_URL` | `https://unione.onrender.com/notesandpapers`, the link written into every PDF (already in `render.yaml`) |
   | `DATABASE_URL`, `SUPABASE_DB_POOLER_URL` | the two Supabase strings from step 1 |
   | `JWT_SECRET` | 32+ random characters: `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
   | `BACKBLAZE_KEY_ID`, `BACKBLAZE_APPLICATION_KEY` (+ `BACKBLAZE_BUCKET`, `BACKBLAZE_ENDPOINT`) | from step 2 |
   | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BACKUP_CHANNEL_ID` | from step 3 |
   | `REVALIDATE_SECRET`, `INDEXNOW_KEY`, `INTERNAL_API_TOKEN` | random strings. `REVALIDATE_SECRET` and `INDEXNOW_KEY` must equal the website's (below). |

   The API **refuses to start in production** when something unsafe is configured (short JWT secret, local database,
   `DEV_AUTH` on, rate limits off, `STORE_FILES=true` without Backblaze, site URL not https). The Render log says which.
5. **Load the data** (from your PC, where the scraped files are; `sync` also writes the search metadata). Nothing is copied from your local test accounts:
   ```powershell
   cd notes-and-papers-backend-repo
   $env:DATABASE_URL = "<production connection string>"
   .\.venv\Scripts\python.exe -m alembic upgrade head
   .\.venv\Scripts\python.exe -m app.cli sync --cached --brand-limit 0
   ```
   (Or use **Admin -> Data imports -> Import everything** once the API is up: it scrapes and imports on the server.)
6. **Create the admin** (same terminal, same `DATABASE_URL`):
   `.\.venv\Scripts\python.exe -m app.cli create-admin you@yourdomain.com "a-long-password"`
7. **Point the website at the API.** Give the API its own address (Render -> Settings -> Custom Domain -> `api.yourdomain.com`),
   then in the website repo: `.env.production` -> `NEXT_PUBLIC_API_URL=https://api.yourdomain.com/api/v1`, and
   `npx wrangler secret put REVALIDATE_SECRET` / `INDEXNOW_KEY` with the same values as Render. Redeploy the website
   (`npm run cf:deploy`).
8. **Check.** Log in at `https://yourdomain.com/login`, open **Admin -> System status** and press the four test
   buttons. Everything should be green except optional items.
9. **Brand the PDFs** (see `docs/PDF-BRANDING.md`). The nightly job brands a batch each night; for a faster start run it by hand from
   GitHub (Actions -> Daily sync -> Run workflow, `brand_limit` 3000) or from your PC with the production values in the
   environment: `python -m app.cli brand --site rtuonline --limit 500`. Papers switch from "link to the
   source" to "served from B2" one by one.
10. **GitHub Actions.** Push this repo to GitHub (the workflows must be at the repo root). Settings -> Secrets and variables ->
    Actions -> add these repository secrets, with the same values as Render: `DATABASE_URL` (Session pooler), `JWT_SECRET`,
    `NEXT_PUBLIC_SITE_URL`, `BRAND_LINK_URL`, `REVALIDATE_SECRET`, `INDEXNOW_KEY`, `BACKBLAZE_KEY_ID`,
    `BACKBLAZE_APPLICATION_KEY`, `BACKBLAZE_BUCKET`, `BACKBLAZE_ENDPOINT`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`,
    `TELEGRAM_BACKUP_CHANNEL_ID`, `RESEND_API_KEY`, `ALERT_EMAIL_TO`. Optional: `GOOGLE_DRIVE_*`, `GOOGLE_SC_*`.
    Then run **Daily sync** once by hand with `brand_limit` 20 and check the log, Backblaze and the Telegram channel.
11. **Keep-alive** (Render free plan only): UptimeRobot or cron-job.org -> `GET https://api.yourdomain.com/healthz` every
    10 minutes. Public pages are cached by the website, so visitors rarely notice a cold start.
11. **Search Console**: add the property, submit `https://yourdomain.com/sitemap.xml`.

## Daily life

| Situation | What to do |
|---|---|
| Is everything configured? | Admin -> System status. |
| New papers on the source sites | Nothing: the nightly GitHub workflow (`daily-sync.yml`) scrapes uoronline, rtuonline and pyqonline, imports, flags removed papers, fills search metadata, brands a batch and refreshes the site. To run it now: Admin -> Data imports -> **Run daily sync** (or `python -m app.cli sync`). |
| A source site changed its layout | The sync keeps the old data (it skips a site that returns under 80% of the known papers) and sends an alert. Fix the scraper in `app/scrape/`, then run the sync again. |
| Manual import / branding | Admin -> Data imports -> Import everything, then PDF branding -> Brand next 200. |
| A paper's file looks wrong | `python -m app.cli brand --slug <slug> --force` (re-downloads and rebuilds it). |
| Changed the cover pages or the footer link | `python -m app.cli brand --force` (redoes every paper). |
| A source link is dead (404) | The paper is flagged `missing_from_source` after a branding attempt. Review in Admin -> Papers. |
| Takedown report | Admin -> Reports -> **resolve + unpublish**. The page is gone from the site within minutes. |
| Wrong classification | Admin -> Review queue / Content -> edit course/term/subject/year. Renaming a slug adds a 301. |
| Duplicate paper | Admin -> paper -> **Merge** into the good one. |
| No-result searches | Admin -> Insights -> zero-result queries = what to add next. |
| Forgot admin password | `python -m app.cli create-admin EMAIL NEW_PASSWORD` (it updates an existing account). |

## If Backblaze cannot supply a file

Every download and preview first checks that the file exists in B2. If it is missing, or B2 is unreachable, the API fetches
the Telegram backup copy and sends it to the visitor directly (up to 20 MB, the Bot API limit). When B2 itself still
answers, the missing object is also put back, so the next visitor gets the normal link. You get one alert per file
("A file was served from the Telegram backup"). A paper with no Telegram copy returns 503 in that situation, so keep
`TELEGRAM_BOT_TOKEN` and `TELEGRAM_BACKUP_CHANNEL_ID` set and let the daily sync back up new papers.

## Which papers visitors see

By default (`PUBLIC_ONLY_WITH_FILES=true`) the website lists only papers whose PDF is already stored, so nobody meets a
"PDF coming soon" page, and the sitemap only holds pages that have a file. The catalogue therefore grows as the nightly sync
brands more papers. Set it to `false` to list every imported paper again (those without a file then show "PDF coming soon").

## Changing the front and back cover pages

Admin -> **Cover pages**: upload a PDF to replace the front or back cover (only its first page is used; portrait, up to 6 MB),
or press **Use the default** to go back to the two PDFs in `public/`. The custom file is kept in Backblaze under `covers/`
and the choice in the `settings` table, so it survives redeploys. Because covers are added when a paper is opened or
downloaded, the change shows on every stored paper within a minute. Older papers that carry their covers inside the file
(about the first few dozen, branded before this feature) keep them until re-branded with `brand --force`.

## No PDFs on the server or on your PC

PDFs live only in Backblaze B2. Branding downloads a source file into memory, brands it, uploads it to B2 and forgets it;
nothing is written to disk, so the VPS/Render container stays small and a redeploy loses nothing.
The only PDFs in the project are the two cover pages in `public/` (needed to brand). The one thing that writes PDFs to
disk is `brand --dry-run` (previews in `data/branded-preview/`). Clean up any time with `python -m app.cli clean-local`
(it only touches `.storage/` once Backblaze is configured, so it can never delete the only copy).
Also in Backblaze: bucket -> Lifecycle Settings -> **Keep only the last version**, so replaced files do not pile up.

## Releases

1. `ruff check app` is clean (CI runs it).
2. Push to `main`: Render builds the image and starts it; `alembic upgrade head` runs first, so migrations are applied
   automatically (set `RUN_MIGRATIONS=false` to turn that off).
3. Check Admin -> System status.

## Troubleshooting

* **API will not start, "Refusing to start in production: ..."**: fix the listed variable in Render and redeploy.
* **Downloads redirect to the source site**: that paper is not branded yet (`brand_info.error` on the paper says why).
* **Download link says expired**: signed links last `DOWNLOAD_URL_TTL_SECONDS` (60); the website creates a fresh one on every click.
* **Website does not show new papers**: Admin -> System status -> "Test website refresh". Needs the same
  `REVALIDATE_SECRET` on both sides and `NEXT_PUBLIC_SITE_URL` pointing at the live website.
* **Branding out of memory on Render free (512 MB)**: lower `BRAND_WORKERS` or run `brand` from your PC.
* **API cold start (30-60 s)**: Render free sleeps after 15 min; see keep-alive above, or use the Starter plan.
* **`prepared statement ... already exists`**: you are using a transaction pooler; use a connection string with
  `-pooler`/port 6543 in `SUPABASE_DB_POOLER_URL` (the app disables statement caching for pooler URLs).
* **Telegram test fails "chat not found"**: the bot must be an administrator of the channel, and the id must start with `-100`.
