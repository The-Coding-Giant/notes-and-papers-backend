"""Conservative metadata recovery. Edition numbers and paper codes are not calendar years."""

from __future__ import annotations

import re
from datetime import date, datetime

# Verified against dated original AIBE paper headers and published examination schedules.
# Evidence and exceptions are documented in docs/SEO-REPAIR.md.
AIBE_EDITION_YEARS = {
    4: 2012, 5: 2013, 6: 2014, 7: 2014, 8: 2015, 9: 2016,
    10: 2017, 11: 2017, 12: 2018, 13: 2018, 14: 2019,
    15: 2021, 16: 2021, 17: 2023, 18: 2023, 19: 2024, 20: 2025, 21: 2026,
}
# These two papers show session 2022-23 in their PDFs and 16 Jan 2023 in their source filenames.
# Never interpret arbitrary six-digit paper codes as dates.
VERIFIED_DATES = {
    "rajasthan-board-class-9-hy-suchna-prodyogiki-ki-avdharna-1-160123-203": date(2023, 1, 16),
    "rajasthan-board-class-9-hy-suchna-prodyogiki-ki-avdharna-computer-160123-203": date(2023, 1, 16),
    # Each booklet was matched by multiple question statements against dated solved papers.
    "jee-lmn-set-a": date(2015, 4, 4),
    "jee-lmn-set-b": date(2015, 4, 4),
    "jee-lmn-set-c": date(2015, 4, 4),
    "jee-lmn-set-d": date(2015, 4, 4),
    "jee-rst-set-e": date(2014, 4, 6),
    "jee-rst-set-f": date(2014, 4, 6),
}
# Reviewed source documents are subject MCQ practice banks with inline answers, not dated examinations.
VERIFIED_PRACTICE_BANKS = {"microbiology-0000", "pharmaceutics-0000", "pharmacology-0000"}


def recover_metadata(slug: str, title: str, kind: str) -> dict:
    result: dict = {}
    for token in re.findall(r"(?<!\d)\d{8}(?!\d)", slug):
        try:
            exam_date = datetime.strptime(token, "%d%m%Y").date()
        except ValueError:
            continue
        if 1980 <= exam_date.year <= datetime.now().year + 1:
            result.update(year=exam_date.year, exam_date=exam_date, evidence=f"explicit source date {token}")
    if not result:
        match = re.match(r"^aibe-(?:question-paper-)?(\d{1,2})(?:-|$)", slug.lower())
        if match and int(match[1]) in AIBE_EDITION_YEARS:
            result.update(year=AIBE_EDITION_YEARS[int(match[1])], evidence=f"verified AIBE edition {match[1]}")
    if slug in VERIFIED_DATES:
        exam_date = VERIFIED_DATES[slug]
        evidence = "question-content match to dated JEE examination paper" if slug.startswith("jee-") else "source filename date and PDF academic-session header"
        result.update(year=exam_date.year, exam_date=exam_date, evidence=evidence)
    if kind == "question_paper" and re.search(r"\b(?:sample|mock|practice)[ -]+(?:question[ -]+)?papers?\b", f"{slug} {title}", re.I):
        result.update(kind="mock_test", kind_evidence="explicit sample/mock/practice paper label")
    if kind == "question_paper" and slug in VERIFIED_PRACTICE_BANKS:
        result.update(kind="mock_test", kind_evidence="reviewed subject practice question bank with inline answers and no examination header")
    return result
