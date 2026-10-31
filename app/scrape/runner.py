from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import get_settings
from app.scrape import pyqonline, rajasthanboard, rtuonline, uoronline
from app.scrape.http import Fetcher
from app.scrape.output import write_site

log = logging.getLogger(__name__)
SITES = {
    "uoronline": uoronline,
    "rtuonline": rtuonline,
    "pyqonline": pyqonline,
    "rajasthanboard": rajasthanboard,
}


def scrape_site(
    site: str,
    *,
    only: set[str] | None = None,
    refresh: bool = False,
    verify_pdfs: bool = False,
    respect_robots: bool = False,
    rate_per_sec: float = 2.0,
) -> tuple[Path, dict]:
    """Scrape one site into data/scraped/<site>/. Returns (output dir, manifest-ish summary)."""
    started = datetime.now(UTC)
    fetcher = Fetcher(get_settings().user_agent, rate_per_sec=rate_per_sec, respect_robots=respect_robots, refresh=refresh)
    entities, resources, problems = SITES[site].scrape(fetcher, only)

    if verify_pdfs:
        log.info("%s: verifying %d PDF links (HEAD)", site, len(resources))
        bad = 0
        for r in resources:
            ok, status, size = fetcher.head_ok(r.pdf_url)
            r.pdf_checked = {"ok": ok, "status": status, "size": size}
            if not ok:
                bad += 1
                problems.append({"type": "pdf_unreachable", "key": r.source_key, "pdf_url": r.pdf_url, "status": status})
        log.info("%s: %d unreachable PDFs", site, bad)

    out = write_site(
        site, entities, resources, problems, fetcher.stats, started,
        {"only": sorted(only) if only else None, "respect_robots": respect_robots, "rate_per_sec": rate_per_sec,
         "verify_pdfs": verify_pdfs, "refresh": refresh},
    )
    return out, {"entities": len(entities), "resources": len(resources), "problems": len(problems), **fetcher.stats}
