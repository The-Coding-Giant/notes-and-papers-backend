"""Source adapter interface (docs/projectflow.md section 7).

Adding a new source = one adapter file + a row in `sources` + a line in `registry`. The rest of the pipeline
never changes. Adapters are plain synchronous code (they run in a worker thread) and never touch the DB.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


class AdapterNotConfigured(Exception):
    """The source row is missing something the adapter needs (e.g. selectors that need a human to inspect the site)."""


@dataclass(frozen=True)
class SourceInfo:
    """Detached, thread-safe copy of the `sources` row."""

    id: str
    name: str
    adapter: str
    base_url: str
    respect_robots: bool = True
    rate_per_sec: float = 2.0
    rights_status: str = "unknown"
    config: dict[str, Any] = field(default_factory=dict)
    user_agent: str = "UniraajPYQBot/1.0"


@dataclass
class RawPaper:
    source_url: str
    title: str
    pdf_url: str | None
    page_meta: dict[str, Any]
    listing_context: dict[str, Any]  # slug, category, listing_page, year hints for the normalizer
    content_hash: str


class SourceAdapter(Protocol):
    name: str

    def discover(self, source: SourceInfo, since: datetime | None) -> Iterator[RawPaper]: ...

    def pdf_allowed(self, source: SourceInfo, url: str) -> bool:
        """Whether the pipeline may download this PDF (robots.txt for crawled sites)."""
        ...
