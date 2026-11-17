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
# Army GD rally papers verified against dated external paper listings (SSC Study, TeachingNinja,
# studyandupdates.com, YouTube tutorial titles). Evidence documented in docs/SEO-REPAIR.md.
VERIFIED_DATES: dict[str, tuple[date, str]] = {
    "rajasthan-board-class-9-hy-suchna-prodyogiki-ki-avdharna-1-160123-203": (date(2023, 1, 16), "source filename date and PDF academic-session header"),
    "rajasthan-board-class-9-hy-suchna-prodyogiki-ki-avdharna-computer-160123-203": (date(2023, 1, 16), "source filename date and PDF academic-session header"),
    # Each booklet was matched by multiple question statements against dated solved papers.
    "jee-lmn-set-a": (date(2015, 4, 4), "question-content match to dated JEE examination paper"),
    "jee-lmn-set-b": (date(2015, 4, 4), "question-content match to dated JEE examination paper"),
    "jee-lmn-set-c": (date(2015, 4, 4), "question-content match to dated JEE examination paper"),
    "jee-lmn-set-d": (date(2015, 4, 4), "question-content match to dated JEE examination paper"),
    "jee-rst-set-e": (date(2014, 4, 6), "question-content match to dated JEE examination paper"),
    "jee-rst-set-f": (date(2014, 4, 6), "question-content match to dated JEE examination paper"),
    # Army Soldier GD rally papers matched to dated source listings (specific exam date confirmed).
    "army-exam-pyq-soldier-general-duty-beg-and-centre-roorkee-amb-set-b-0000": (date(2021, 3, 28), "rally-wise paper listed on SSC Study and TeachingNinja as BEG Centre Roorkee 28 March 2021"),
    "army-exam-pyq-soldier-general-duty-maratha-light-inf-centre-belgaum-ban-set-a-0000": (date(2023, 1, 15), "rally-centre paper identified via YouTube tutorial as Belgaum centre Army GD 15 January 2023"),
    "army-exam-pyq-soldier-general-duty-ro-hq-jabalpur-jab-set-a-0000": (date(2020, 11, 1), "rally-wise paper listed on studyandupdates as RO HQ Jabalpur 01 Nov 2020"),
    "army-exam-pyq-soldier-general-duty-ro-hq-pune-pun-set-a-0000": (date(2020, 11, 1), "rally-wise paper listed on studyandupdates as RO HQ Pune 01 Nov 2020"),
}
# Papers with confirmed year but no reliably sourced specific exam date.
# Ramgarh/Kumaon share the same 50 questions (Set B/Set A of the same 2020 rally batch).
# MEG Bangalore shares the same 50 questions as Maratha Light Inf Belgaum (15 Jan 2023 rally batch).
VERIFIED_YEARS: dict[str, tuple[int, str]] = {
    "army-exam-pyq-cantre-ramgarh-cantt-dan-set-b-0000": (2020, "rally paper listed on SSC Study and TeachingNinja as Punjab Regt Centre Ramgarh Cantt 2020"),
    "army-exam-pyq-soldier-general-duty-kumaon-regt-centre-ranikhet-luc-set-a-0000": (2020, "identical 50-question set to Ramgarh Cantt 2020 Army GD paper (same rally batch, Set A/B pair)"),
    "army-exam-pyq-soldier-general-duty-meg-bangalore-ban-set-c-0000": (2023, "identical question set to Maratha Light Inf Belgaum 15 January 2023 paper (same rally batch, different set)"),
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
        exam_date, evidence = VERIFIED_DATES[slug]
        result.update(year=exam_date.year, exam_date=exam_date, evidence=evidence)
    if not result.get("year") and slug in VERIFIED_YEARS:
        year, evidence = VERIFIED_YEARS[slug]
        result.update(year=year, evidence=evidence)
    if kind == "question_paper" and re.search(r"\b(?:sample|mock|practice)[ -]+(?:question[ -]+)?papers?\b", f"{slug} {title}", re.I):
        result.update(kind="mock_test", kind_evidence="explicit sample/mock/practice paper label")
    if kind == "question_paper" and slug in VERIFIED_PRACTICE_BANKS:
        result.update(kind="mock_test", kind_evidence="reviewed subject practice question bank with inline answers and no examination header")
    return result
