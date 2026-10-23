"""Writes a site scrape to data/scraped/<site>/ in the documented format, and reads it back for the importer."""

from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from app.scrape.http import DATA_DIR
from app.scrape.model import Entity, Resource, to_dict

SCRAPED = DATA_DIR / "scraped"

README = """# Scraped data

Written by `python -m app.cli scrape`. Read by `python -m app.cli import`. Safe to delete: it is regenerated
(raw page HTML is cached in data/raw so a re-scrape does not hit the sites again unless you pass --refresh).

Per site (`data/scraped/<site>/`):

| File | Contents |
|---|---|
| `entities.json` | courses / exams / boards / sister university sites: slug, name, source url, sections, resource count |
| `resources.jsonl` | one JSON object per PDF resource (see below) |
| `resources.csv` | the same, flattened for spreadsheets |
| `problems.json` | records the parser could not fully understand (nothing is dropped silently) |
| `manifest.json` | when it ran, counts, fetch statistics, parser flags summary |

## resources.jsonl record

```
site, source_key (stable id "<site>:<path>"), slug, kind (question_paper|mock_test|syllabus|notes|answer_key|solution),
title (clean), raw_title (as on the site), pdf_url (DIRECT link on the source site), page_url (wrapper page or null),
year, session, exam_date, language, subject, paper_code, tags[], flags[],
placements[]: { entity_type (course|exam|board), entity_slug, entity_name, section, section_key, position,
                group, term_kind (part|semester|year), term_number }
```

A paper listed under several courses (e.g. BA, BSc and BCom share "General Hindi") is ONE record with several
placements. `flags` lists parser warnings (`no_subject`, `no_year`, `short_subject`, `unparsed_section`...).
"""


def write_site(
    site: str,
    entities: list[Entity],
    resources: list[Resource],
    problems: list[dict],
    stats: dict,
    started: datetime,
    config: dict,
) -> Path:
    out = SCRAPED / site
    out.mkdir(parents=True, exist_ok=True)
    (SCRAPED / "README.md").write_text(README, encoding="utf-8")
    resources = sorted(resources, key=lambda r: r.source_key)
    entities = sorted(entities, key=lambda e: (e.type, e.slug))

    (out / "entities.json").write_text(json.dumps([to_dict(e) for e in entities], ensure_ascii=False, indent=1), encoding="utf-8")
    with (out / "resources.jsonl").open("w", encoding="utf-8") as f:
        for r in resources:
            f.write(json.dumps(to_dict(r), ensure_ascii=False) + "\n")
    with (out / "resources.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["source_key", "kind", "title", "year", "session", "subject", "paper_code", "language", "entities", "sections", "pdf_url", "flags"])
        for r in resources:
            w.writerow([
                r.source_key, r.kind, r.title, r.year or "", r.session or "", r.subject or "", r.paper_code or "", r.language or "",
                "|".join(sorted({p.entity_slug for p in r.placements})), "|".join(sorted({p.section for p in r.placements})),
                r.pdf_url, ",".join(r.flags),
            ])
    (out / "problems.json").write_text(json.dumps(problems, ensure_ascii=False, indent=1), encoding="utf-8")

    flag_counts = Counter(f for r in resources for f in r.flags)
    kinds = Counter(r.kind for r in resources)
    manifest = {
        "site": site,
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "entities": dict(Counter(e.type for e in entities)),
        "resources": len(resources),
        "resource_kinds": dict(kinds),
        "placements": sum(len(r.placements) for r in resources),
        "multi_placed_resources": sum(1 for r in resources if len(r.placements) > 1),
        "flags": dict(flag_counts),
        "problems": len(problems),
        "fetch": stats,
        "config": config,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def read_site(site: str) -> tuple[list[dict], list[dict]]:
    """(entities, resources) as plain dicts, exactly as written."""
    d = SCRAPED / site
    if not (d / "resources.jsonl").exists():
        raise FileNotFoundError(f"{d} has no scrape yet. Run: python -m app.cli scrape {site}")
    entities = json.loads((d / "entities.json").read_text(encoding="utf-8"))
    resources = [json.loads(line) for line in (d / "resources.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    return entities, resources
