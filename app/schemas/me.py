from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.public import PaperSummary


class MeOut(BaseModel):
    id: uuid.UUID
    email: str | None
    display_name: str | None
    role: Literal["user", "moderator", "admin"]
    avatar: str | None = None
    phone: str | None = None
    college: str | None = None
    state: str | None = None
    city: str | None = None
    course: str | None = None


class ProfileIn(BaseModel):
    """Every field is optional; an empty string clears a value."""

    display_name: str | None = Field(default=None, max_length=80)
    avatar: str | None = Field(default=None, max_length=60, pattern=r"^[a-z0-9-]+:[A-Za-z0-9_-]{1,40}$|^$")
    phone: str | None = Field(default=None, max_length=20, pattern=r"^\+?[0-9 ()-]{7,20}$|^$")
    college: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, max_length=60)
    city: str | None = Field(default=None, max_length=60)
    course: str | None = Field(default=None, max_length=80)


class BookmarkIn(BaseModel):
    paper_slug: str = Field(min_length=1, max_length=300)


class DownloadItem(BaseModel):
    paper: PaperSummary
    downloaded_at: datetime


class PresignIn(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    size_bytes: int = Field(gt=0)
    content_type: str = "application/pdf"


class PresignOut(BaseModel):
    key: str
    upload_url: str
    method: Literal["PUT"] = "PUT"
    headers: dict[str, str]
    max_bytes: int


class UploadCompleteIn(BaseModel):
    key: str = Field(min_length=1, max_length=300)
    title: str = Field(min_length=3, max_length=200)
    subject_id: uuid.UUID | None = None
    # Alternative to subject_id for people who cannot see internal ids: a term plus a free-text subject name.
    term_id: uuid.UUID | None = None
    subject_name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    year: int | None = Field(default=None, ge=1950, le=2100)
    kind: Literal["question_paper", "solution", "syllabus", "notes"] = "question_paper"


class UploadCompleteOut(BaseModel):
    paper_id: uuid.UUID
    kind: str = "paper"  # "paper" or "note"
    status: str
    duplicate_of_existing_file: bool
