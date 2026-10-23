"""Official university site (uniraj.ac.in) - the preferred source.

The page structure of the official site has to be inspected by a person (and its robots.txt/terms honoured)
before this can run unattended, so the adapter refuses to start until `paper_url_regex` is set in
sources.config. Everything else (crawl, robots, rate limit, PDF pairing) is inherited from generic_site.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime

from app.pipeline.adapters.base import AdapterNotConfigured, RawPaper, SourceInfo
from app.pipeline.adapters.generic_site import GenericSiteAdapter


class UniRajAdapter(GenericSiteAdapter):
    name = "uniraj"

    def discover(self, source: SourceInfo, since: datetime | None = None) -> Iterator[RawPaper]:
        if "paper_url_regex" not in source.config:
            raise AdapterNotConfigured(
                "uniraj: set `paper_url_regex` (and optionally include/exclude) in sources.config after "
                "inspecting the official site's question-paper pages."
            )
        return super().discover(source, since)
