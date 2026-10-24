"""Shared SELECTs for published papers and their conversion to response models."""

from __future__ import annotations

from sqlalchemy import Select, select

from app.core.config import get_settings
from app.db.models import Course, Exam, File, Paper, PaperStatus, Subject, Term, University
from app.schemas.public import PaperSummary

SUMMARY_COLUMNS = (
    Paper.slug,
    Paper.title,
    Paper.year,
    Paper.session,
    Paper.paper_code,
    Paper.kind,
    Paper.language,
    Paper.section,
    Paper.updated_at,
    University.slug.label("university_slug"),
    University.name.label("university_name"),
    Exam.name.label("exam_name"),
    Exam.slug.label("exam_slug"),
    Course.name.label("course_name"),
    Course.slug.label("course_slug"),
    Term.kind.label("term_kind"),
    Term.number.label("term_number"),
    Term.slug.label("term_slug"),
    Subject.name.label("subject_name"),
    Subject.slug.label("subject_slug"),
    File.thumbnail_key.label("thumbnail_key"),
)


def published_papers(*columns) -> Select:
    """FROM papers LEFT JOIN subject/term/course/exam (a paper sits in a course tree or under an exam), published only."""
    cols = columns or SUMMARY_COLUMNS
    return (
        select(*cols)
        .select_from(Paper)
        .outerjoin(Subject, Paper.subject_id == Subject.id)
        .outerjoin(Term, Paper.term_id == Term.id)
        .outerjoin(Course, Paper.course_id == Course.id)
        .outerjoin(University, Course.university_id == University.id)
        .outerjoin(Exam, Paper.exam_id == Exam.id)
        .outerjoin(File, Paper.file_id == File.id)
        .where(visible_papers())
    )


def visible_papers():
    """SQL condition for the papers visitors may see: published, and (by default) with their PDF stored."""
    cond = Paper.status == PaperStatus.published
    if get_settings().public_only_with_files:
        cond = cond & Paper.file_id.is_not(None)
    return cond


def thumbnail_url(key: str | None) -> str | None:
    base = get_settings().storage_public_base.rstrip("/")
    return f"{base}/{key}" if (key and base) else None


def to_summary(row) -> PaperSummary:
    m = row._mapping
    return PaperSummary(
        slug=m["slug"], title=m["title"], year=m["year"], session=m["session"], paper_code=m["paper_code"],
        kind=m["kind"], course_name=m["course_name"], course_slug=m["course_slug"],
        term_kind=m["term_kind"].value if hasattr(m["term_kind"], "value") else m["term_kind"],
        term_number=m["term_number"], term_slug=m["term_slug"], subject_name=m["subject_name"],
        university_slug=m["university_slug"], university_name=m["university_name"], exam_name=m["exam_name"], exam_slug=m["exam_slug"], section=m["section"], language=m["language"],
        subject_slug=m["subject_slug"], thumbnail_url=thumbnail_url(m["thumbnail_key"]),
        updated_at=m["updated_at"],
    )
