"""Unified 1-on-1 support chat helpers.

Ensures every user or browser guest maps to at most ONE conversation row in `chat_conversations`
regardless of how many messages they send.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChatConversation, ChatMessage


def normalize_identity(
    guest_id: str | None,
    email: str | None,
    name: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Return `(norm_guest_id, norm_email, norm_name)`.

    If `email` is provided without `@` and `name` is empty, treat it gracefully as `name`.
    """
    raw_email = (email or "").strip()
    norm_name = (name or "").strip()[:80] or None
    norm_email: str | None = None

    if raw_email:
        if "@" in raw_email and "." in raw_email.split("@", 1)[-1]:
            norm_email = raw_email.lower()[:120]
        elif not norm_name:
            norm_name = raw_email[:80]

    norm_guest_id = (guest_id or "").strip()[:120] or None
    return norm_guest_id, norm_email, norm_name


async def find_guest_conversation(
    session: AsyncSession,
    guest_id: str | None,
    email: str | None,
) -> ChatConversation | None:
    """Find the single conversation belonging to this user or browser guest."""
    norm_guest_id, norm_email, _ = normalize_identity(guest_id, email, None)

    if norm_email:
        conv = (
            await session.execute(
                select(ChatConversation).where(
                    (ChatConversation.guest_key == f"email:{norm_email}")
                    | (func.lower(ChatConversation.guest_email) == norm_email)
                )
            )
        ).scalar_one_or_none()
        if conv:
            return conv

    if norm_guest_id:
        conv = (
            await session.execute(
                select(ChatConversation).where(ChatConversation.guest_key == f"guest:{norm_guest_id}")
            )
        ).scalar_one_or_none()
        if conv:
            return conv

    return None


async def load_conversation_messages(
    session: AsyncSession,
    conversation_id: uuid.UUID,
) -> list[ChatMessage]:
    return list(
        (
            await session.execute(
                select(ChatMessage)
                .where(ChatMessage.conversation_id == conversation_id)
                .order_by(ChatMessage.created_at.asc())
            )
        )
        .scalars()
        .all()
    )


async def append_guest_message(
    session: AsyncSession,
    *,
    guest_id: str | None,
    email: str | None,
    name: str | None,
    text: str,
) -> tuple[ChatConversation, list[ChatMessage]]:
    """Resolve or create ONE conversation for this guest/user and append their message."""
    norm_guest_id, norm_email, norm_name = normalize_identity(guest_id, email, name)
    clean_text = text.strip()
    now = datetime.now(UTC)

    conv_by_email: ChatConversation | None = None
    conv_by_guest: ChatConversation | None = None

    if norm_email:
        conv_by_email = (
            await session.execute(
                select(ChatConversation).where(
                    (ChatConversation.guest_key == f"email:{norm_email}")
                    | (func.lower(ChatConversation.guest_email) == norm_email)
                )
            )
        ).scalar_one_or_none()

    if norm_guest_id:
        conv_by_guest = (
            await session.execute(
                select(ChatConversation).where(ChatConversation.guest_key == f"guest:{norm_guest_id}")
            )
        ).scalar_one_or_none()

    # Merge anonymous guest conversation into verified email conversation if both exist
    if conv_by_email and conv_by_guest and conv_by_email.id != conv_by_guest.id:
        await session.execute(
            update(ChatMessage)
            .where(ChatMessage.conversation_id == conv_by_guest.id)
            .values(conversation_id=conv_by_email.id)
        )
        conv_by_email.unread_by_admin += conv_by_guest.unread_by_admin
        await session.delete(conv_by_guest)
        await session.flush()
        conv = conv_by_email
    elif conv_by_email:
        conv = conv_by_email
    elif conv_by_guest:
        conv = conv_by_guest
        if norm_email:
            conv.guest_key = f"email:{norm_email}"
            conv.guest_email = norm_email
    else:
        guest_key = (
            f"email:{norm_email}"
            if norm_email
            else f"guest:{norm_guest_id or uuid.uuid4().hex}"
        )
        short_tag = (norm_guest_id or uuid.uuid4().hex)[:4].upper()
        fallback_name = (
            norm_name
            or (norm_email.split("@", 1)[0] if norm_email else f"Guest #{short_tag}")
        )
        conv = ChatConversation(
            guest_key=guest_key,
            guest_name=fallback_name,
            guest_email=norm_email,
            unread_by_admin=0,
            unread_by_guest=0,
            last_message_at=now,
        )
        session.add(conv)
        await session.flush()

    if norm_name and (not conv.guest_name or conv.guest_name.startswith("Guest #") or conv.guest_name == "Student"):
        conv.guest_name = norm_name
    elif norm_email and not conv.guest_email:
        conv.guest_email = norm_email

    msg = ChatMessage(
        conversation_id=conv.id,
        sender="guest",
        text=clean_text,
        created_at=now,
    )
    session.add(msg)

    conv.last_message_text = clean_text[:300]
    conv.last_message_sender = "guest"
    conv.last_message_at = now
    conv.unread_by_admin = (conv.unread_by_admin or 0) + 1
    conv.unread_by_guest = 0

    await session.commit()
    await session.refresh(conv)
    messages = await load_conversation_messages(session, conv.id)
    return conv, messages
