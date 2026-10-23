"""Backup copies of stored PDFs: a Telegram channel and (optionally) a Google Drive folder.

R2 serves the files; these two are only insurance. Both are best effort: a failed backup is reported and retried by the
next `brand --force`, it never blocks a paper from being published.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.core.config import ROOT, Settings

log = logging.getLogger(__name__)
TELEGRAM_LIMIT = 50 * 1024 * 1024  # Bot API upload limit


@dataclass
class TelegramBackup:
    message_id: int
    file_id: str


def telegram_enabled(s: Settings) -> bool:
    return bool(s.telegram_bot_token and s.telegram_backup_channel_id)


def backup_to_telegram(s: Settings, data: bytes, filename: str, caption: str) -> TelegramBackup:
    if len(data) > TELEGRAM_LIMIT:
        raise ValueError("file is larger than Telegram's 50 MB bot limit")
    # Telegram allows a channel only about 20 messages a minute: when it says "retry after N seconds", wait and try again.
    for attempt in range(1, 7):
        r = httpx.post(
            f"https://api.telegram.org/bot{s.telegram_bot_token}/sendDocument",
            data={"chat_id": s.telegram_backup_channel_id, "caption": caption[:900]},
            files={"document": (filename, data, "application/pdf")},
            timeout=120,
        )
        body = r.json()
        if body.get("ok"):
            break
        wait = (body.get("parameters") or {}).get("retry_after")
        if r.status_code == 429 and wait and attempt < 6:
            time.sleep(min(int(wait) + 1, 90))
            continue
        raise RuntimeError(f"Telegram: {body.get('description', r.status_code)}")
    msg = body["result"]
    return TelegramBackup(message_id=int(msg["message_id"]), file_id=msg["document"]["file_id"])


def fetch_from_telegram(s: Settings, file_id: str) -> bytes:
    """Download a backed-up PDF from Telegram (the Bot API serves files up to 20 MB)."""
    base = f"https://api.telegram.org/bot{s.telegram_bot_token}"
    info = httpx.get(f"{base}/getFile", params={"file_id": file_id}, timeout=30).json()
    if not info.get("ok"):
        raise RuntimeError(f"Telegram: {info.get('description', 'getFile failed')}")
    r = httpx.get(f"https://api.telegram.org/file/bot{s.telegram_bot_token}/{info['result']['file_path']}", timeout=120)
    r.raise_for_status()
    return r.content


def delete_telegram_message(s: Settings, message_id: int) -> None:
    """Remove an old backup copy from the channel (best effort; Telegram refuses after 48 hours for some chats)."""
    httpx.post(
        f"https://api.telegram.org/bot{s.telegram_bot_token}/deleteMessage",
        data={"chat_id": s.telegram_backup_channel_id, "message_id": message_id},
        timeout=30,
    )


def drive_enabled(s: Settings) -> bool:
    return bool(s.google_drive_credentials_json and s.google_drive_folder_id)


def _drive_session(s: Settings):
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    raw = s.google_drive_credentials_json.strip()
    info = json.loads(raw) if raw.startswith("{") else json.loads(Path(raw if Path(raw).is_absolute() else ROOT / raw).read_text("utf-8"))
    creds = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/drive"])
    return AuthorizedSession(creds)


def backup_to_drive(s: Settings, data: bytes, filename: str) -> str:
    """Upload into the shared folder (multipart upload, fine for files up to 5 MB x 4). Returns the Drive file id."""
    session = _drive_session(s)
    meta = json.dumps({"name": filename, "parents": [s.google_drive_folder_id]})
    boundary = "np_boundary_8f2c"
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
        f"--{boundary}\r\nContent-Type: application/pdf\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--".encode()
    r = session.post(
        "https://www.googleapis.com/upload/drive/v3/files",
        params={"uploadType": "multipart", "fields": "id", "supportsAllDrives": "true"},
        data=body,
        headers={"Content-Type": f"multipart/related; boundary={boundary}"},
        timeout=120,
    )
    if r.status_code >= 400:
        raise RuntimeError(f"Google Drive: {r.status_code} {r.text[:200]}")
    return r.json()["id"]
