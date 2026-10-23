"""Development helpers (never imported by the API): sample PDFs and demo content."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from urllib.parse import quote

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.text import clip, slugify
from app.db.models import (
    Bookmark,
    Course,
    Download,
    File,
    Note,
    Paper,
    PaperStatus,
    Report,
    RightsStatus,
    Subject,
    Term,
)
from app.services.storage import get_storage, paper_key, sha256_hex


def make_pdf(*lines: str) -> bytes:
    """A real, parseable one-page PDF containing the given text lines."""
    esc = lambda s: s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")  # noqa: E731
    body = "BT /F1 12 Tf 72 720 Td 16 TL " + " ".join(f"({esc(line)}) Tj T*" for line in lines) + " ET"
    stream = body.encode("latin-1", "replace")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


DEMO_PDF_BASE = os.environ.get("DEMO_PDF_BASE", "http://localhost:8000/api/v1/dev/sample.pdf")

DEMO = [
    # course, term, subject, years
    ("bca", "part-1", "Operating System", (2021, 2022, 2023)),
    ("bca", "part-1", "Database Management", (2022, 2023)),
    ("bca", "part-2", "Data Structures", (2022, 2023)),
    ("bsc", "part-1", "Physics", (2020, 2021, 2022, 2023)),
    ("bsc", "part-1", "Chemistry", (2022, 2023)),
    ("ba", "part-1", "Hindi Literature", (2022, 2023)),
    ("bcom", "part-1", "Business Accounting", (2023,)),
]


async def load_demo_data(session: AsyncSession) -> int:
    """Insert published sample papers with real (tiny) PDFs so the whole site can be exercised locally."""
    if get_settings().is_production:
        raise RuntimeError("demo data is for development only")
    created = 0
    store = get_settings().store_files
    storage = get_storage() if store else None
    for course_slug, term_slug, subject_name, years in DEMO:
        course = (await session.execute(select(Course).where(Course.slug == course_slug))).scalar_one()
        term = (await session.execute(select(Term).where(Term.course_id == course.id, Term.slug == term_slug))).scalar_one()
        sslug = slugify(subject_name)
        subject = (await session.execute(select(Subject).where(Subject.term_id == term.id, Subject.slug == sslug))).scalar_one_or_none()
        if subject is None:
            subject = Subject(term_id=term.id, name=subject_name, slug=sslug)
            session.add(subject)
            await session.flush()
        for year in years:
            slug = f"{course_slug}-{term_slug}-{sslug}-{year}-question-paper"
            if (await session.execute(select(Paper.id).where(Paper.slug == slug))).first():
                continue
            label = term_slug.replace("-", " ").title()
            title = f"{course.name} {label} {subject_name} {year} Question Paper"
            text = f"{course.name} {label} {subject_name} Examination {year}. Attempt all questions. Q1. Define the key terms of {subject_name}."
            file = None
            if store:
                data = make_pdf(text, "Time: 3 hours   Max marks: 75")
                sha = sha256_hex(data)
                file = (await session.execute(select(File).where(File.sha256 == sha))).scalar_one_or_none()
                if file is None:
                    storage.put(paper_key(sha), data)
                    file = File(sha256=sha, r2_key=paper_key(sha), size_bytes=len(data), pages=1, text_extracted=True)
                    session.add(file)
                    await session.flush()
                original = f"https://example.invalid/{slug}.pdf"
            else:
                # Link-only mode: no file is stored; the "original source" is a sample PDF served by the dev API.
                original = f"{DEMO_PDF_BASE}?title={quote(title)}"
            session.add(
                Paper(
                    subject_id=subject.id, term_id=term.id, course_id=course.id, file_id=file.id if file else None,
                    source_url=f"demo:{slug}", original_pdf_url=original, title=title,
                    slug=slug, year=year, kind="question_paper",
                    rights_status=RightsStatus.owned if store else RightsStatus.link_only,
                    status=PaperStatus.published, confidence=1, content_text=text if store else None,
                    published_at=datetime.now(UTC),
                    meta_title=clip(f"{subject_name} {year} Question Paper - {course.name} {label} Rajasthan University", 60),
                    meta_description=clip(f"{subject_name} {course.name} {label} {year} question paper PDF. View online or download free.", 155),
                )
            )
            created += 1
    await session.commit()
    return created


async def remove_demo_data(session: AsyncSession) -> int:
    """Delete everything load_demo_data created (papers whose source_url starts with "demo:")."""
    if get_settings().is_production:
        raise RuntimeError("demo data is for development only")
    rows = (await session.execute(select(Paper.id, Paper.file_id).where(Paper.source_url.like("demo:%")))).all()
    ids = [r[0] for r in rows]
    file_ids = {r[1] for r in rows if r[1]}
    if ids:
        for model in (Download, Bookmark, Report):
            await session.execute(delete(model).where(model.paper_id.in_(ids)))
        await session.execute(delete(Paper).where(Paper.id.in_(ids)))
        if file_ids:  # only files that belonged to demo papers, and only if nothing else (papers, notes) uses them
            used_by_papers = select(Paper.file_id).where(Paper.file_id.is_not(None))
            used_by_notes = select(Note.file_id).where(Note.file_id.is_not(None))
            await session.execute(
                delete(File).where(File.id.in_(file_ids), ~File.id.in_(used_by_papers), ~File.id.in_(used_by_notes))
            )
    await session.commit()
    return len(ids)
