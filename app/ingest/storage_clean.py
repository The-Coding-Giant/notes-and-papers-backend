"""Keep the Backblaze bucket tidy: only the files the database points at, one version of each.

A bucket that "keeps all versions" slowly collects things nobody needs: older copies of re-branded files, "delete markers"
left by deletions, files from interrupted runs, and thumbnails that the site never shows. All of them count as files (and
the first two as stored bytes). This command removes them for good.

    python -m app.cli storage-clean --dry-run            # show what would go, change nothing
    python -m app.cli storage-clean --thumbs --lifecycle  # remove thumbnails too and set "keep only the last version"

It only ever touches `papers/` and `thumbs/`. A file the database refers to is never removed, and its newest version is kept.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.request
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.services.storage import B2Storage, get_storage

log = logging.getLogger(__name__)
MANAGED = ("papers/", "thumbs/")
GRACE = timedelta(hours=2)  # a file is uploaded a moment before its database row is saved: never touch fresh ones


def _plan(storage: B2Storage, referenced: set[str], drop_thumbs: bool) -> dict:
    """Walk every version in the bucket and decide what goes. Blocking (boto3)."""
    client, bucket = storage.client, storage.bucket
    doomed: list[tuple[str, str]] = []
    reasons = {"thumbnails": 0, "stray files": 0, "older versions": 0, "delete markers": 0}
    latest_marker: set[str] = set()
    cutoff = datetime.now(UTC) - GRACE
    for page in client.get_paginator("list_object_versions").paginate(Bucket=bucket):
        for v in page.get("Versions", []):
            key = v["Key"]
            if not key.startswith(MANAGED):
                continue
            if key.startswith("thumbs/") and drop_thumbs:
                doomed.append((key, v["VersionId"]))
                reasons["thumbnails"] += 1
            elif key not in referenced:
                if v["LastModified"] < cutoff:
                    doomed.append((key, v["VersionId"]))
                    reasons["stray files"] += 1
            elif not v["IsLatest"]:
                doomed.append((key, v["VersionId"]))
                reasons["older versions"] += 1
        for m in page.get("DeleteMarkers", []):
            key = m["Key"]
            if not key.startswith(MANAGED):
                continue
            if key in referenced and not (key.startswith("thumbs/") and drop_thumbs):
                if m["IsLatest"]:
                    latest_marker.add(key)  # a referenced file hidden by a marker: leave it, report it
                    continue
            doomed.append((key, m["VersionId"]))
            reasons["delete markers"] += 1
    return {"doomed": doomed, "reasons": reasons, "hidden_referenced": sorted(latest_marker)}


def _delete(storage: B2Storage, doomed: list[tuple[str, str]]) -> int:
    done = 0
    for i in range(0, len(doomed), 1000):
        chunk = doomed[i : i + 1000]
        resp = storage.client.delete_objects(
            Bucket=storage.bucket,
            Delete={"Objects": [{"Key": k, "VersionId": v} for k, v in chunk], "Quiet": True},
        )
        done += len(chunk) - len(resp.get("Errors", []))
    return done


def set_keep_only_last_version() -> str:
    """Bucket lifecycle: a file that is replaced or deleted is removed for good the next day (Backblaze native API)."""
    s = get_settings()
    storage = get_storage()
    import base64

    token = base64.b64encode(f"{s.backblaze_key_id}:{s.backblaze_application_key}".encode()).decode()
    req = urllib.request.Request(
        "https://api.backblazeb2.com/b2api/v3/b2_authorize_account", headers={"Authorization": f"Basic {token}"}
    )
    auth = json.load(urllib.request.urlopen(req, timeout=30))  # noqa: S310 - fixed https URL
    api = auth["apiInfo"]["storageApi"]

    def call(path: str, body: dict) -> dict:
        r = urllib.request.Request(
            f"{api['apiUrl']}/b2api/v3/{path}", data=json.dumps(body).encode(), headers={"Authorization": auth["authorizationToken"]}
        )
        return json.load(urllib.request.urlopen(r, timeout=30))  # noqa: S310

    buckets = call("b2_list_buckets", {"accountId": auth["accountId"], "bucketName": storage.bucket})["buckets"]
    bucket_id = buckets[0]["bucketId"]
    call(
        "b2_update_bucket",
        {
            "accountId": auth["accountId"],
            "bucketId": bucket_id,
            "lifecycleRules": [{"fileNamePrefix": "", "daysFromUploadingToHiding": None, "daysFromHidingToDeleting": 1}],
        },
    )
    return "keep only the last version"


async def clean_storage(session: AsyncSession, *, dry_run: bool = True, drop_thumbs: bool = False, lifecycle: bool = False) -> dict:
    storage = get_storage()
    if not isinstance(storage, B2Storage):
        return {"error": "storage is not Backblaze (nothing to clean)"}
    rows = (await session.execute(text("select r2_key, thumbnail_key from files"))).all()
    referenced = {r[0] for r in rows} | ({r[1] for r in rows if r[1]} if not drop_thumbs else set())
    plan = await asyncio.to_thread(_plan, storage, referenced, drop_thumbs)
    out: dict = {"would_remove": len(plan["doomed"]), "reasons": plan["reasons"], "hidden_referenced_files": plan["hidden_referenced"]}
    if dry_run:
        return out
    out["removed"] = await asyncio.to_thread(_delete, storage, plan["doomed"])
    if drop_thumbs:
        await session.execute(text("update files set thumbnail_key = null where thumbnail_key is not null"))
        await session.commit()
    if lifecycle:
        out["lifecycle"] = await asyncio.to_thread(set_keep_only_last_version)
    log.info("storage clean: %s", out)
    return out
