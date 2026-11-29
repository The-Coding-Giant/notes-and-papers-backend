"""File storage. Backblaze B2 (S3 API via boto3) in production; a local folder when it is not configured.

boto3 is blocking, so every call from async code goes through `asyncio.to_thread` (the `a*` methods).
Keys: `papers/{sha256[:2]}/{sha256}.pdf`, `thumbs/{sha256}.webp`, `uploads/{user}/{uuid}.pdf` (docs section 8).
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Protocol

from app.core.config import ROOT, Settings, get_settings


def paper_key(sha256: str) -> str:
    return f"papers/{sha256[:2]}/{sha256}.pdf"


def thumb_key(sha256: str) -> str:
    return f"thumbs/{sha256}.webp"


class Storage(Protocol):
    kind: str

    def put(self, key: str, data: bytes, content_type: str = "application/pdf") -> None: ...
    def get(self, key: str) -> bytes: ...
    def head(self, key: str) -> int | None: ...
    def delete(self, key: str) -> None: ...
    def signed_url(
        self, key: str, expires: int = 300, *, filename: str | None = None, inline: bool = False
    ) -> str | None: ...
    def presigned_put(self, key: str, content_type: str, expires: int = 600) -> str | None: ...


class LocalStorage:
    """Dev/test only. `signed_url` is None, so the API streams the file itself."""

    kind = "local"

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("invalid storage key")
        return p

    def put(self, key: str, data: bytes, content_type: str = "application/pdf") -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def head(self, key: str) -> int | None:
        p = self._path(key)
        return p.stat().st_size if p.exists() else None

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def signed_url(
        self, key: str, expires: int = 300, *, filename: str | None = None, inline: bool = False
    ) -> str | None:
        return None

    def presigned_put(self, key: str, content_type: str, expires: int = 600) -> str | None:
        return None

    def path_for(self, key: str) -> Path:
        return self._path(key)


def _discover_b2(key_id: str, app_key: str) -> tuple[str, str]:
    """Ask Backblaze for the S3 endpoint and, when the key is limited to one bucket, that bucket's name."""
    import base64
    import json
    import urllib.request

    token = base64.b64encode(f"{key_id}:{app_key}".encode()).decode()
    req = urllib.request.Request(
        "https://api.backblazeb2.com/b2api/v3/b2_authorize_account", headers={"Authorization": f"Basic {token}"}
    )
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed https URL
        data = json.load(r)
    api = data.get("apiInfo", {}).get("storageApi", {})
    return api.get("s3ApiUrl", ""), (api.get("bucketName") or "")


class B2Storage:
    """Backblaze B2 through its S3-compatible API (boto3)."""

    kind = "b2"

    def __init__(self, s: Settings):
        import boto3
        from botocore.config import Config

        endpoint, bucket = s.backblaze_endpoint, s.backblaze_bucket
        if not endpoint or not bucket:
            found_endpoint, found_bucket = _discover_b2(s.backblaze_key_id, s.backblaze_application_key)
            endpoint, bucket = endpoint or found_endpoint, bucket or found_bucket
        if not endpoint or not bucket:
            raise RuntimeError(
                "Backblaze bucket or endpoint unknown: set BACKBLAZE_BUCKET and BACKBLAZE_ENDPOINT "
                "(for example https://s3.us-west-004.backblazeb2.com) in .env"
            )
        if not endpoint.startswith("http"):
            endpoint = f"https://{endpoint}"
        # s3.<region>.backblazeb2.com -> region, needed to sign requests
        region = endpoint.split("//", 1)[1].split(".")[1] if endpoint.count(".") >= 3 else "us-west-004"
        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=s.backblaze_key_id,
            aws_secret_access_key=s.backblaze_application_key,
            region_name=region,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=6, read_timeout=25,  # a stuck bucket must not hold a page (or a download) for a minute
                # Recent boto3 adds checksum headers B2 does not accept on every call; only send them when required.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    def put(self, key: str, data: bytes, content_type: str = "application/pdf") -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def head(self, key: str) -> int | None:
        from botocore.exceptions import ClientError

        try:
            return int(self.client.head_object(Bucket=self.bucket, Key=key)["ContentLength"])
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def signed_url(
        self, key: str, expires: int = 300, *, filename: str | None = None, inline: bool = False
    ) -> str | None:
        params = {"Bucket": self.bucket, "Key": key}
        if inline:
            params["ResponseContentDisposition"] = "inline"
            params["ResponseContentType"] = "application/pdf"
        elif filename:
            params["ResponseContentDisposition"] = f'attachment; filename="{filename}"'
        return self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=expires)

    def presigned_put(self, key: str, content_type: str, expires: int = 600) -> str | None:
        return self.client.generate_presigned_url(
            "put_object", Params={"Bucket": self.bucket, "Key": key, "ContentType": content_type}, ExpiresIn=expires
        )


_storage: Storage | None = None


def get_storage() -> Storage:
    global _storage
    if _storage is None:
        s = get_settings()
        _storage = B2Storage(s) if s.storage_configured else LocalStorage(ROOT / ".storage")
    return _storage


def set_storage(storage: Storage | None) -> None:
    global _storage
    _storage = storage


# The extra buckets ("new" = second account, "third" = third account). None when a bucket is not configured.
_extra: dict[str, Storage | None] = {}
_extra_failed_at: dict[str, float] = {}


def get_extra_storage(name: str) -> Storage | None:
    """The bucket called `name` ("new" or "third"), or None when it is not configured (or could not be set up a moment ago)."""
    if _extra.get(name) is not None:
        return _extra[name]
    s = get_settings()
    if not getattr(s, f"{name}_storage_configured"):
        return None
    import time
    import types

    if time.monotonic() - _extra_failed_at.get(name, -1e9) < 60:  # do not retry a broken setup on every request
        return None
    try:
        _extra[name] = B2Storage(
            types.SimpleNamespace(  # B2Storage only reads these four settings
                backblaze_endpoint=getattr(s, f"{name}_backblaze_endpoint"),
                backblaze_bucket=getattr(s, f"{name}_backblaze_bucket"),
                backblaze_key_id=getattr(s, f"{name}_backblaze_key_id"),
                backblaze_application_key=getattr(s, f"{name}_backblaze_application_key"),
            )
        )
    except Exception:  # noqa: BLE001
        _extra_failed_at[name] = time.monotonic()
        return None
    return _extra[name]


def get_new_storage() -> Storage | None:
    return get_extra_storage("new")


def get_third_storage() -> Storage | None:
    return get_extra_storage("third")


def set_new_storage(storage: Storage | None) -> None:
    _extra["new"] = storage


# async helpers -------------------------------------------------------------------------------

async def aput(key: str, data: bytes, content_type: str = "application/pdf") -> None:
    await asyncio.to_thread(get_storage().put, key, data, content_type)


async def aget(key: str) -> bytes:
    return await asyncio.to_thread(get_storage().get, key)


async def adelete(key: str) -> None:
    await asyncio.to_thread(get_storage().delete, key)


async def ahead(key: str) -> int | None:
    return await asyncio.to_thread(get_storage().head, key)


async def asigned_url(key: str, expires: int = 300, filename: str | None = None, inline: bool = False) -> str | None:
    return await asyncio.to_thread(lambda: get_storage().signed_url(key, expires, filename=filename, inline=inline))


def _extra_or_raise(name: str) -> Storage:
    st = get_extra_storage(name)
    if st is None:
        raise RuntimeError(f"the {name} bucket is not configured")
    return st


async def bucket_head(name: str, key: str) -> int | None:
    return await asyncio.to_thread(_extra_or_raise(name).head, key)


async def bucket_put(name: str, key: str, data: bytes, content_type: str = "application/pdf") -> None:
    await asyncio.to_thread(_extra_or_raise(name).put, key, data, content_type)


async def bucket_signed_url(name: str, key: str, expires: int = 300, filename: str | None = None, inline: bool = False) -> str | None:
    st = get_extra_storage(name)
    if st is None:
        return None
    return await asyncio.to_thread(lambda: st.signed_url(key, expires, filename=filename, inline=inline))


async def anew_head(key: str) -> int | None:
    return await bucket_head("new", key)


async def anew_put(key: str, data: bytes, content_type: str = "application/pdf") -> None:
    await bucket_put("new", key, data, content_type)


async def anew_signed_url(key: str, expires: int = 300, filename: str | None = None, inline: bool = False) -> str | None:
    return await bucket_signed_url("new", key, expires, filename, inline)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
