"""User submissions. They enter through the API (`POST /uploads/complete`) into the moderation queue,
so there is nothing to crawl. The adapter exists so the `uploads` source row is a normal source in the admin UI."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime

from app.pipeline.adapters.base import RawPaper, SourceInfo


class UploadsAdapter:
    name = "uploads"

    def discover(self, source: SourceInfo, since: datetime | None = None) -> Iterator[RawPaper]:
        return iter(())

    def pdf_allowed(self, source: SourceInfo, url: str) -> bool:
        return False
