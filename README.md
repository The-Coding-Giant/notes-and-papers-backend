# Notes & Papers: backend

FastAPI API and automation for the Notes & Papers platform: previous-year question papers from **uoronline.com**,
**rtuonline.com** and **pyqonline.com**, branded and served from our own storage. The Next.js site lives in a separate repo.

```
GitHub Actions (nightly)             Render                      Cloudflare
  scrape 3 sites -> import   ->      FastAPI  <-- JSON/Bearer -- Next.js site
  brand PDFs -> store                  |  ^
        |                              v  |
        +------> Supabase Postgres    Backblaze B2 (PDFs)  +  Telegram (backup copy)
        +--------- revalidate the site + IndexNow ------------------> search engines
```

* **API** (`app/main.py`, `app/routers/`): public catalogue and search, accounts, downloads, admin.
* **Pipeline** (`app/ingest/`, `app/scrape/`, `app/pdf/`): scrape, import, SEO metadata, PDF branding. Runs in GitHub Actions
  (`python -m app.cli sync`) or from your PC; same code, same database.
* **Files**: only in Backblaze B2 (private, 60-second signed links). Every paper is also copied to a Telegram channel; if B2
  cannot supply a file the API serves the Telegram copy. No PDF is kept on the server.

## Run it locally

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env                                # then fill it in (see below)
docker compose up -d db                             # or point DATABASE_URL at any PostgreSQL 15+
alembic upgrade head
python -m app.cli check                             # prints what is configured and what to fix; never prints secrets
uvicorn app.main:app --reload                       # http://localhost:8000/docs (docs are hidden in production)
```

Load the catalogue: `python -m app.cli sync --brand-limit 0` (scrape + import + search metadata, no PDFs).
Create an admin: `python -m app.cli create-admin EMAIL PASSWORD`.

## Configuration (`.env`, see `.env.example`)

| Group | Variables |
|---|---|
| Database | `DATABASE_URL` (Supabase Session pooler, port 5432), `SUPABASE_DB_POOLER_URL` (Transaction pooler, port 6543, API only) |
| Login | `JWT_SECRET` (32+ random characters) |
| Files | `BACKBLAZE_KEY_ID`, `BACKBLAZE_APPLICATION_KEY`, `BACKBLAZE_BUCKET`, `BACKBLAZE_ENDPOINT` |
| Backups and alerts | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BACKUP_CHANNEL_ID`, `TELEGRAM_CHAT_ID`, `RESEND_API_KEY`, `ALERT_EMAIL_TO` |
| Website link | `NEXT_PUBLIC_SITE_URL`, `REVALIDATE_SECRET`, `INDEXNOW_KEY`, `INTERNAL_API_TOKEN` |
| PDF branding | `BRAND_LINK_URL` (the footer link; set here only, never in the admin), `BRAND_FOOTER_TEXT`, cover paths |

With `ENVIRONMENT=production` the API refuses to start on unsafe settings (dev login on, rate limits off, local database,
files without storage); the message says what to change.

## The nightly job

`.github/workflows/daily-sync.yml` runs `python -m app.cli sync` at 02:30 IST: scrape the three sites, add new papers, flag
removed ones (never deleted), fill search metadata, brand and store a batch of unbranded PDFs, refresh the website and ping
search engines. If a site returns under 80% of the papers we know, that site is skipped and you get an alert.
Run it by hand from the Actions tab (choose the site and how many PDFs to brand) or with the admin button
**Data imports -> Run daily sync**.

## CLI

| Command | Does |
|---|---|
| `sync [site] [--brand-limit N] [--cached]` | the nightly job |
| `scrape` / `import` | scrape listing pages into `data/scraped/`; load them into the database |
| `brand [--site] [--slug] [--limit] [--force] [--dry-run]` | brand source PDFs and store them |
| `seo-meta` | write title, description and keywords for papers that have none |
| `seo-sync` | page issues report and Search Console numbers |
| `learn-mark` | teach the watermark remover a new mark picture |
| `clean-local` | delete PDFs kept on this machine (previews) |
| `weekly-report` / `digest` / `link-check` | reports and a check that stored files exist |
| `check`, `create-admin` | setup check, admin account |

## Deploy

[docs/RUNBOOK.md](docs/RUNBOOK.md) has the full steps: Supabase, Backblaze, Telegram, Render (`render.yaml`), GitHub secrets.
PDF branding details: [docs/PDF-BRANDING.md](docs/PDF-BRANDING.md). Decisions: [docs/DECISIONS.md](docs/DECISIONS.md).

## Layout

```
app/            main.py, cli.py
  core/         config, security, deps, errors, rate limit, logging
  db/           models, session, migrations (Alembic)
  routers/      public, me, admin, ops, internal
  services/     search, storage, filesend, backups, seo, notify, revalidate
  scrape/       site scrapers (family, uoronline, rtuonline, pyqonline)
  ingest/       importer, SEO metadata, branding batches, sync
  pdf/          watermark removal, covers, footer
.github/        ci.yml, daily-sync.yml, daily-crawl.yml, weekly-report.yml, keepalive.yml
public/         front and back cover PDFs (needed for branding)
```
