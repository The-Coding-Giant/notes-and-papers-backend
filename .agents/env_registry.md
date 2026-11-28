# Environment Variable Registry (notes-and-papers-backend-repo)

All variables are loaded from `.env` via `pydantic-settings` in `app/core/config.py`.

| Variable | Type | Default | Required? | Sensitive? | Purpose |
|---|---|---|---|---|---|
| `ENVIRONMENT` | String | `"development"` | No | No | `"development"` or `"production"`. Disables docs and dev auth in production. |
| `DATABASE_URL` | String | `postgresql+asyncpg://...` | Yes | Yes | Primary PostgreSQL URL. Auto-converted to asyncpg driver with credential escaping. |
| `SUPABASE_DB_POOLER_URL` | String | `""` | Yes | Yes | **Production connection.** Supabase Transaction/Session Pooler on port 5432. |
| `SUPABASE_URL` | String | `""` | No | No | Supabase project API URL (mirrored as `NEXT_PUBLIC_SUPABASE_URL`). |
| `SUPABASE_ANON_KEY` | String | `""` | No | Yes | Public Supabase client key. |
| `JWT_SECRET` | String | `""` | Yes | Yes | Secret key for signing/verifying HS256 auth tokens. (Fallback: `SUPABASE_JWT_SECRET`). |
| `BACKBLAZE_KEY_ID` | String | `""` | Yes (for files) | Yes | Backblaze B2 Application Key ID (S3 compatible). |
| `BACKBLAZE_APPLICATION_KEY` | String | `""` | Yes (for files) | Yes | Backblaze B2 Application Key secret. |
| `BACKBLAZE_BUCKET` | String | `""` | Yes (for files) | No | Backblaze B2 bucket name where PDFs are stored. |
| `BACKBLAZE_ENDPOINT` | String | `""` | Yes (for files) | No | S3 endpoint URL (e.g. `https://s3.us-west-004.backblazeb2.com`). |
| `STORAGE_PUBLIC_BASE` | String | `""` | No | No | Optional public CDN URL for thumbnail access. |
| `TELEGRAM_BOT_TOKEN` | String | `""` | Yes (for backups)| Yes | Telegram bot token used for alerts and PDF backup dispatch. |
| `TELEGRAM_CHAT_ID` | String | `""` | No | Yes | Chat ID for operational notifications and system alerts. |
| `TELEGRAM_BACKUP_CHANNEL_ID`| String | `""` | Yes (for backups)| Yes | Telegram private channel ID where every paper PDF is mirrored. |
| `RESEND_API_KEY` | String | `""` | No | Yes | API key for transactional emails and contact reports. |
| `ALERT_EMAIL_TO` | String | `""` | No | No | Destination email address for critical alerts (`thecodinggiant@gmail.com`). |
| `NEXT_PUBLIC_SITE_URL` | String | `"http://localhost:3010"` | No | No | Base URL of frontend application for CORS and absolute links. |
| `REVALIDATE_SECRET` | String | `""` | Yes | Yes | Shared secret for triggering Next.js on-demand ISR revalidation. |
| `INTERNAL_API_TOKEN` | String | `""` | Yes | Yes | Bearer token for accessing `/api/v1/internal/*` endpoints. |
| `INDEXNOW_KEY` | String | `""` | No | Yes | Key for submitting updated URLs to IndexNow search engines. |
| `GOOGLE_SC_CREDENTIALS_JSON`| String | `""` | No | Yes | Google Search Console service account JSON credentials. |
| `GOOGLE_SC_SITE_URL` | String | `""` | No | No | GSC verified property URL. |
| `GITHUB_REPO` | String | `"The-Coding-Giant/notes-and-papers-backend"` | No | No | Target repository for workflow dispatch. |
| `GITHUB_WORKFLOW_FILE` | String | `"daily-sync.yml"` | No | No | Workflow file to trigger via GitHub Actions dispatch. |
| `GITHUB_TOKEN_DISPATCH` | String | `""` (built-in default) | No | Yes | GitHub PAT with `workflow` scope to dispatch runs. |
| `USER_AGENT` | String | `"UniraajPYQBot/1.0..."`| No | No | Bot User-Agent header sent during crawls. |
| `TRUST_PROXY` | Boolean | `false` | No | No | Trust reverse proxy headers (`X-Forwarded-For`). |
| `DEV_AUTH` | Boolean | `false` | No | No | Enables `POST /api/v1/dev/login` locally without Supabase. |
| `STORE_FILES` | Boolean | `false` | No | No | `false` = link-only mode (no PDF download/storage). `true` = store in B2. |
| `BRAND_TEXT` | String | `"Notes & Papers"` | No | No | Brand name injected into PDF metadata (author/producer). |
| `BRAND_FOOTER_TEXT` | String | `"Download more..."`| No | No | Footer link text replacing removed watermark addresses. |
| `BRAND_LINK_URL` | String | `""` | Yes (for branding)| No| Target URL for PDF footer link. |
| `BRAND_REMOVE_ANY_WATERMARK`| Boolean | `true` | No | No | Scans for any URL watermark using RapidOCR if available. |
| `BRAND_FIND_TEXT` | String | `"uoronline.com,..."`| No | No | Comma-separated watermark patterns to remove. |
| `COVER_FRONT_PATH` | String | `"public/Notes_...Front.pdf"` | No | No | Path to front cover PDF. |
| `COVER_BACK_PATH` | String | `"public/Notes_...Back.pdf"` | No | No | Path to back cover PDF. |
| `MAX_PDF_MB` | Integer | `20` | No | No | Maximum permitted file size in MB. |
| `SOURCE_HOST_ALLOWLIST` | String | `"uoronline.com,..."`| No | No | Allowed download hostnames (SSRF prevention). |
| `BRAND_WORKERS` | Integer | `4` | No | No | Concurrent processes for batch PDF branding. |
| `COVERS_AT_DOWNLOAD` | Boolean | `true` | No | No | Prepends/appends covers on-the-fly at download time to save storage. |
| `PUBLIC_ONLY_WITH_FILES`| Boolean | `true` | No | No | If true, public catalog only displays papers that have stored files. |
| `DOWNLOAD_URL_TTL_SECONDS`| Integer | `60` | No | No | Expiration lifetime for presigned Backblaze B2 download URLs. |
| `GOOGLE_DRIVE_CREDENTIALS_JSON`| String | `""` | No | Yes | Service account JSON for optional secondary Google Drive backups. |
| `GOOGLE_DRIVE_FOLDER_ID` | String | `""` | No | No | Target folder ID in Google Drive. |
| `RATE_LIMITS_ENABLED` | Boolean | `true` | No | No | Sliding-window IP rate limiting toggle. |
| `NEW_BACKBLAZE_KEY_ID` | String | `""` | No | Yes | Key id of a key limited to the NEW bucket (second Backblaze account). Not the master key (S3 rejects it). |
| `NEW_BACKBLAZE_APPLICATION_KEY` | String | `""` | No | Yes | Secret of that key. Empty key id/secret = new bucket off. |
| `NEW_BACKBLAZE_BUCKET` | String | `""` | No | No | New bucket name (`firstpdfvault`). |
| `THIRD_BACKBLAZE_KEY_ID` | String | `""` | No | Yes | Key id of a key limited to the THIRD bucket (third Backblaze account). Tried first for `files.in_third_bucket`; order third -> new -> old -> Telegram. |
| `THIRD_BACKBLAZE_APPLICATION_KEY` | String | `""` | No | Yes | Secret of that key. Empty = third bucket off. |
| `THIRD_BACKBLAZE_BUCKET` | String | `""` | No | No | Third bucket name (`my-third-bucket`). |
| `THIRD_BACKBLAZE_ENDPOINT` | String | `""` | No | No | Its S3 endpoint (`https://s3.us-east-005.backblazeb2.com`). |
| `NEW_BACKBLAZE_ENDPOINT` | String | `""` | No | No | Its S3 endpoint, e.g. `https://s3.eu-central-003.backblazeb2.com`. |
