"""Stage 3: classify discovered papers against what is stored. Pure, so it is table-testable.

Papers that were not seen are only *flagged* `missing_from_source`; nothing is ever deleted automatically.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.pipeline.adapters.base import RawPaper


@dataclass(frozen=True)
class Existing:
    paper_id: object
    source_hash: str | None
    has_file: bool


@dataclass
class Diff:
    new: list[RawPaper] = field(default_factory=list)
    changed: list[RawPaper] = field(default_factory=list)
    retry: list[RawPaper] = field(default_factory=list)  # unchanged, but the file never made it to storage
    unchanged: list[RawPaper] = field(default_factory=list)
    missing_urls: list[str] = field(default_factory=list)  # stored for this source but not discovered now
    seen_urls: set[str] = field(default_factory=set)

    @property
    def discovered(self) -> int:
        return len(self.seen_urls)


def classify(existing: dict[str, Existing], discovered: list[RawPaper], *, wants_file: bool, force: bool = False) -> Diff:
    d = Diff()
    for raw in discovered:
        if raw.source_url in d.seen_urls:  # a page reachable twice is one paper
            continue
        d.seen_urls.add(raw.source_url)
        old = existing.get(raw.source_url)
        if old is None:
            d.new.append(raw)
        elif force or old.source_hash != raw.content_hash:
            d.changed.append(raw)
        elif wants_file and raw.pdf_url and not old.has_file:
            d.retry.append(raw)
        else:
            d.unchanged.append(raw)
    d.missing_urls = sorted(set(existing) - d.seen_urls)
    return d
