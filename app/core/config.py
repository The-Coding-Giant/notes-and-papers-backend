from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, unquote

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


def _quote_credentials(url: str) -> str:
    """Passwords copied from a dashboard often contain @ : / # ? and break URL parsing ("...:pa@ss@host" reads host
    as "ss@host"). Split at the LAST "@" and percent-encode the user and password. Already-encoded input is untouched."""
    scheme, sep, rest = url.partition("://")
    if not sep or "@" not in rest:
        return url
    userinfo, _, hostpart = rest.rpartition("@")  # the host never contains "@", the password may
    host, slash, tail = hostpart.partition("/")
    user, colon, password = userinfo.partition(":")
    enc = lambda v: quote(unquote(v), safe="")  # noqa: E731 - unquote first so %40 is not double-encoded
    cred = enc(user) + (":" + enc(password) if colon else "")
    return f"{scheme}://{cred}@{host}{slash}{tail}"


def to_async_url(url: str) -> str:
    """Accept postgres:// and postgresql:// URLs (as Supabase prints them), force the asyncpg driver, fix credentials."""
    if not url:
        return url
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            url = "postgresql+asyncpg://" + url[len(prefix):]
            break
    return _quote_credentials(url)


class Settings(BaseSettings):
    """Every variable here is listed in .env.example (docs/projectflow.md section 16)."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True)

    environment: str = "development"
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/pyq"
    supabase_db_pooler_url: str = ""

    # NEXT_PUBLIC_SUPABASE_URL is accepted too, so one value copied from the dashboard works in both repos.
    supabase_url: str = Field(default="", validation_alias=AliasChoices("SUPABASE_URL", "NEXT_PUBLIC_SUPABASE_URL"))
    supabase_anon_key: str = ""
    # Secret that signs and verifies the API's own login tokens (HS256). JWT_SECRET is the name to use; the old
    # SUPABASE_JWT_SECRET is still accepted. Generate one: python -c "import secrets; print(secrets.token_urlsafe(48))"
    jwt_secret: str = Field(default="", validation_alias=AliasChoices("JWT_SECRET", "SUPABASE_JWT_SECRET"))

    # File storage: Backblaze B2 through its S3-compatible API. Bucket and endpoint are optional when the application
    # key is restricted to one bucket (they are then looked up from Backblaze at start).
    backblaze_key_id: str = ""
    backblaze_key_name: str = ""  # only a label, never used to sign anything
    backblaze_application_key: str = ""
    backblaze_bucket: str = ""
    backblaze_endpoint: str = ""  # e.g. https://s3.us-west-004.backblazeb2.com
    storage_public_base: str = ""  # optional public URL of the bucket (thumbnails)

    # The NEW bucket (a second Backblaze account) holds the finished PDFs of the most downloaded papers. A paper marked
    # `files.in_new_bucket` is served from it first; if that fails the old bucket above is tried, then the Telegram backup.
    # Every paper not marked goes straight to the old bucket. Leave these empty to switch the new bucket off.
    new_backblaze_key_id: str = ""
    new_backblaze_application_key: str = ""
    new_backblaze_bucket: str = ""
    new_backblaze_endpoint: str = ""  # e.g. https://s3.eu-central-003.backblazeb2.com

    # The THIRD bucket (a third Backblaze account) is tried before all others for the papers marked `files.in_third_bucket`.
    # Order of attempts: third -> new -> old -> Telegram backup. Leave these empty to switch it off.
    third_backblaze_key_id: str = ""
    third_backblaze_application_key: str = ""
    third_backblaze_bucket: str = ""
    third_backblaze_endpoint: str = ""  # e.g. https://s3.us-east-005.backblazeb2.com

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_backup_channel_id: str = ""
    # The PUBLIC channel where the daily posts go (an @username or a numeric id). Never the backup channel: it holds the PDFs.
    telegram_promo_channel: str = ""

    # The language model that writes the daily posts, e-mails and chat replies (Google Gemini, free tier). Empty = off.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-lite-latest"
    resend_api_key: str = ""
    alert_email_to: str = ""

    next_public_site_url: str = "http://localhost:3010"
    revalidate_secret: str = ""
    audit_log_enabled: bool = False  # admin actions are not recorded (the owner does not need the audit log)
    internal_api_token: str = ""
    indexnow_key: str = ""

    google_sc_credentials_json: str = ""
    google_sc_site_url: str = ""

    github_repo: str = "The-Coding-Giant/notes-and-papers-backend"
    github_workflow_file: str = "daily-crawl.yml"
    github_token_dispatch: str = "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"

    user_agent: str = "UniraajPYQBot/1.0 (+https://yoursite/contact)"
    trust_proxy: bool = False
    # Local development only: enables POST /api/v1/dev/login so the site works without a Supabase project.
    dev_auth: bool = False
    # false = link-only mode: never download or store PDFs; pages and downloads point at the original source URL.
    store_files: bool = False
    # --- PDF branding (python -m app.cli brand): watermark replacement + front/back cover pages ---------------
    brand_text: str = "Notes & Papers"  # brand name written into the PDF properties (author / producer)
    brand_footer_text: str = "Download more Notes & Papers"  # the linked line that replaces the bottom watermark
    brand_link_url: str = ""  # where the footer line links. Required: taken from this variable only
    # Remove EVERY website-address watermark found on a scanned page (any site), not only the ones in BRAND_FIND_TEXT.
    # Needs the rapidocr-onnxruntime package to read the text; without it only the uoronline mark is removed.
    brand_remove_any_watermark: bool = True
    brand_find_text: str = "uoronline.com,rtuonline.com,pyqonline.com,rajasthanboard.com"  # watermark text(s) to look for, comma separated
    cover_front_path: str = "public/Notes_and_Papers_Front.pdf"
    cover_back_path: str = "public/Notes_and_Papers_Back.pdf"
    max_pdf_mb: int = 20  # hard limit for source and branded files
    source_host_allowlist: str = "uoronline.com,rtuonline.com,pyqonline.com,rajasthanboard.com"  # only these hosts are ever downloaded from
    brand_workers: int = 2
    # Thumbnails are not shown anywhere (the bucket is private) and double the number of stored files: off.
    make_thumbnails: bool = False
    # True: stored PDFs hold only the paper (about 0.5 MB smaller each); the front and back covers are added when a file is
    # served. Keeps the whole catalogue inside Backblaze's free 10 GB.
    covers_at_download: bool = True
    # True: the public site lists only papers whose PDF is already stored, so no visitor meets "PDF coming soon".
    public_only_with_files: bool = True
    download_url_ttl_seconds: int = 60  # lifetime of a signed storage download link
    # Optional second backup besides Telegram: a Google Drive folder shared with a service account.
    google_drive_credentials_json: str = ""  # the JSON itself, or a path to the JSON file
    google_drive_folder_id: str = ""

    # Turn off only for local end-to-end runs that submit many forms from one IP.
    rate_limits_enabled: bool = True

    @field_validator("database_url", "supabase_db_pooler_url")
    @classmethod
    def _async_driver(cls, v: str) -> str:
        return to_async_url(v)

    @property
    def max_pdf_bytes(self) -> int:
        return self.max_pdf_mb * 1024 * 1024

    @property
    def find_texts(self) -> list[str]:
        return [t.strip() for t in self.brand_find_text.split(",") if t.strip()]

    @property
    def allowed_hosts(self) -> list[str]:
        return [h.strip().lower() for h in self.source_host_allowlist.split(",") if h.strip()]

    @property
    def supabase_jwt_secret(self) -> str:  # name kept for the code that already uses it
        return self.jwt_secret

    def production_problems(self) -> tuple[list[str], list[str]]:
        """(errors, warnings) for a production deployment. Errors stop the API from starting; warnings show in the
        admin System page. Never contains secret values."""
        errors: list[str] = []
        warnings: list[str] = []
        if len(self.jwt_secret) < 32:
            errors.append("JWT_SECRET is missing or shorter than 32 characters")
        if self.dev_auth:
            errors.append("DEV_AUTH must be false in production")
        if not self.rate_limits_enabled:
            errors.append("RATE_LIMITS_ENABLED must be true in production")
        if not self.site_url.startswith("https://"):
            errors.append("NEXT_PUBLIC_SITE_URL must be the public https:// address of the website")
        if any(h in self.effective_database_url for h in ("localhost", "127.0.0.1", "@db:")):
            errors.append("DATABASE_URL points at a local database")
        if self.store_files and not self.storage_configured:
            errors.append("STORE_FILES=true needs BACKBLAZE_KEY_ID and BACKBLAZE_APPLICATION_KEY (files would otherwise be lost on every deploy)")
        if not self.brand_link_url.startswith("https://"):
            warnings.append("BRAND_LINK_URL is not an https:// address (it is written into every branded PDF)")
        if not self.revalidate_secret:
            warnings.append("REVALIDATE_SECRET is not set: the website will not refresh after an import")
        if not self.internal_api_token:
            warnings.append("INTERNAL_API_TOKEN is not set: the internal endpoints are closed")
        if not self.trust_proxy:
            warnings.append("TRUST_PROXY is false: rate limits and download logs will see the proxy's IP, not the visitor's")
        if not (self.telegram_bot_token and self.telegram_backup_channel_id) and not (
            self.google_drive_credentials_json and self.google_drive_folder_id
        ):
            warnings.append("No backup target configured (Telegram or Google Drive)")
        return errors, warnings

    @property
    def site_url(self) -> str:
        return self.next_public_site_url.rstrip("/")

    @property
    def effective_database_url(self) -> str:
        """The API on Render should use the pooled URL when one is configured."""
        return self.supabase_db_pooler_url or self.database_url

    @property
    def uses_pooler(self) -> bool:
        return bool(self.supabase_db_pooler_url) or ":6543" in self.database_url or "pooler." in self.database_url

    @property
    def storage_configured(self) -> bool:
        return bool(self.backblaze_key_id and self.backblaze_application_key)

    @property
    def new_storage_configured(self) -> bool:
        return bool(self.new_backblaze_key_id and self.new_backblaze_application_key)

    @property
    def third_storage_configured(self) -> bool:
        return bool(self.third_backblaze_key_id and self.third_backblaze_application_key)

    @property
    def dev_auth_enabled(self) -> bool:
        return self.dev_auth and not self.is_production and bool(self.supabase_jwt_secret)

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
