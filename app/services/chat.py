"""Account-owned one-to-one support chat. Browser identity never selects a conversation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChatConversation, ChatMessage


async def find_user_conversation(
    session: AsyncSession, user_id: object, *, lock: bool = False,
) -> ChatConversation | None:
    # Keep the existing unique key column: no schema change is needed. Legacy guest/email
    # threads remain visible to staff, but are never claimed using a caller-supplied email.
    stmt = select(ChatConversation).where(ChatConversation.guest_key == f"user:{user_id}")
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def load_conversation_messages(
    session: AsyncSession, conversation_id: uuid.UUID,
) -> list[ChatMessage]:
    return list(
        (await session.execute(
            select(ChatMessage)
            .where(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        )).scalars().all()
    )


async def append_user_message(
    session: AsyncSession, *, user_id: object, email: str | None, name: str | None, text: str,
) -> tuple[ChatConversation, list[ChatMessage]]:
    """Create/reuse one thread per account, serializing sends and unread-counter updates."""
    now = datetime.now(UTC)
    identity = {
        "guest_name": (name or "").strip()[:80] or (email.split("@", 1)[0] if email else "Student"),
        "guest_email": email,
    }
    # The unique upsert also locks an existing row until commit, so simultaneous first
    # messages cannot create duplicate threads or lose unread increments.
    await session.execute(
        insert(ChatConversation)
        .values(guest_key=f"user:{user_id}", **identity, last_message_at=now)
        .on_conflict_do_update(index_elements=[ChatConversation.guest_key], set_=identity)
    )
    conv = await find_user_conversation(session, user_id, lock=True)
    assert conv is not None
    clean_text = text.strip()
    session.add(ChatMessage(conversation_id=conv.id, sender="guest", text=clean_text, created_at=now))
    conv.last_message_text = clean_text[:300]
    conv.last_message_sender = "guest"
    conv.last_message_at = now
    conv.unread_by_admin = (conv.unread_by_admin or 0) + 1
    # Sending does not acknowledge admin replies that have not yet been displayed.
    await session.flush()
    messages = await load_conversation_messages(session, conv.id)
    await session.commit()
    return conv, messages
