"""Preview/apply evidenced repairs to missing paper metadata without changing public slugs."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog, Course, Exam, Paper, Source, Subject, Term, University
from app.ingest.seo_meta import build_meta
from app.scrape.metadata import recover_metadata


async def repair_metadata(session: AsyncSession, *, apply: bool = False) -> list[dict]:
    stmt = (
        select(Paper, Course.name, University.name, Term.kind, Term.number, Subject.name, Exam.name)
        .outerjoin(Course, Course.id == Paper.course_id)
        .outerjoin(University, University.id == Course.university_id)
        .outerjoin(Term, Term.id == Paper.term_id)
        .outerjoin(Subject, Subject.id == Paper.subject_id)
        .outerjoin(Exam, Exam.id == Paper.exam_id)
        .join(Source, Source.id == Paper.source_id)
        .where(Paper.year.is_(None), Paper.status == "published", Source.adapter.in_(["pyqonline", "rajasthanboard", "rtuonline"]))
    )
    if apply:
        stmt = stmt.with_for_update(of=Paper)
    repairs = []
    for paper, course, university, term_kind, term_number, subject, exam in (await session.execute(stmt)).all():
        recovered = recover_metadata(paper.slug, paper.title, paper.kind)
        changes = {k: recovered[k] for k in ("year", "kind", "exam_date") if k in recovered and recovered[k] != getattr(paper, k) and (k != "exam_date" or paper.exam_date is None)}
        if not changes:
            continue
        facts = {
            "id": paper.id, "title": paper.title, "kind": paper.kind, "year": paper.year,
            "session": paper.session, "paper_code": paper.paper_code, "language": paper.language,
            "course_name": course, "university_name": university,
            "term_kind": term_kind.value if term_kind else None, "term_number": term_number,
            "subject_name": subject, "exam_name": exam,
        }
        before = {k: getattr(paper, k) for k in changes}
        entry = {
            "id": str(paper.id), "slug": paper.slug, "source_url": paper.source_url,
            "before": before, "after": changes,
            "evidence": recovered.get("evidence") or recovered.get("kind_evidence"),
        }
        repairs.append(entry)
        if apply:
            old_meta = build_meta(facts)
            new_meta = build_meta({**facts, **changes})
            for field, old, new in zip(("meta_title", "meta_description", "meta_keywords"), old_meta, new_meta, strict=True):
                # Preserve custom admin metadata; update only missing or recognizably generated values.
                if getattr(paper, field) is None or getattr(paper, field) == old:
                    setattr(paper, field, new)
            for key, value in changes.items():
                setattr(paper, key, value)
            session.add(AuditLog(
                action="paper.metadata_repair", entity="paper", entity_id=str(paper.id),
                diff={"before": {k: str(v) if v is not None else None for k, v in before.items()},
                      "after": {k: str(v) for k, v in changes.items()}, "evidence": entry["evidence"]},
            ))
    if apply:
        await session.commit()
    return repairs
