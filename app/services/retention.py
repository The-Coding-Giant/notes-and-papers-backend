"""Delete data that is not needed any more, so the small free database stays small and little personal data is kept.

* Support chats: a conversation with no new message for CHAT_KEEP_DAYS days is deleted with all its messages.
* Audit log: not kept (the owner does not need it). While AUDIT_LOG_ENABLED is false every row is deleted; if it is turned on
  again, rows older than AUDIT_KEEP_DAYS days are deleted.

Run nightly (`python -m app.cli purge-old-data --apply`); without --apply it only counts.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings

CHAT_KEEP_DAYS = 7
AUDIT_KEEP_DAYS = 7


async def purge_old_data(session: AsyncSession, *, apply: bool = False, log_fn: Callable[[str], None] = print) -> dict:
    audit_keep = None if get_settings().audit_log_enabled is False else AUDIT_KEEP_DAYS
    chat_where = "last_message_at < now() - make_interval(days => :d)"
    audit_where = "true" if audit_keep is None else "created_at < now() - make_interval(days => :a)"
    params = {"d": CHAT_KEEP_DAYS, "a": audit_keep or 0}

    chats = (await session.execute(text(f"select count(*) from chat_conversations where {chat_where}"), params)).scalar_one()
    messages = (await session.execute(text(
        f"select count(*) from chat_messages where conversation_id in (select id from chat_conversations where {chat_where})"), params)).scalar_one()
    audits = (await session.execute(text(f"select count(*) from audit_log where {audit_where}"), params)).scalar_one()
    out = {"chat_conversations": chats, "chat_messages": messages, "audit_rows": audits, "applied": apply}
    log_fn(f"{chats} support conversation(s) ({messages} messages) idle for {CHAT_KEEP_DAYS}+ days; "
           f"{audits} audit row(s) to remove; mode: {'APPLY' if apply else 'DRY RUN'}")
    if apply:
        # Messages go with their conversation (ON DELETE CASCADE).
        await session.execute(text(f"delete from chat_conversations where {chat_where}"), params)
        await session.execute(text(f"delete from audit_log where {audit_where}"), params)
        await session.commit()
    return out
