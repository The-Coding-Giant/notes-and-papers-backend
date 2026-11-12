"""Add 1-on-1 chat_conversations and chat_messages tables (no ticket clutter)

Revision ID: 0008
Revises: 0007
"""
from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_conversations (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            guest_key text NOT NULL UNIQUE,
            guest_name text,
            guest_email text,
            unread_by_admin integer NOT NULL DEFAULT 0,
            unread_by_guest integer NOT NULL DEFAULT 0,
            last_message_text text,
            last_message_sender text,
            last_message_at timestamptz NOT NULL DEFAULT now(),
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chat_conversations_last_msg ON chat_conversations (last_message_at DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chat_conversations_email ON chat_conversations (lower(guest_email))"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_messages (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            conversation_id uuid NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
            sender text NOT NULL CHECK (sender IN ('guest', 'admin')),
            text text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chat_messages_conv_created ON chat_messages (conversation_id, created_at ASC)"
    )

    # RLS lockdown matching migration 0007
    for t in ("chat_conversations", "chat_messages"):
        op.execute(f"ALTER TABLE IF EXISTS public.{t} ENABLE ROW LEVEL SECURITY;")
    op.execute("REVOKE ALL ON public.chat_conversations, public.chat_messages FROM anon, authenticated;")

    # One-time clean backfill: group legacy contact/support_chat reports by user email into 1 conversation per user
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            """
            SELECT id, reason, details, email, status, created_at
            FROM reports
            WHERE paper_id IS NULL
              AND (reason IS NULL OR reason IN ('support_chat', 'contact'))
            ORDER BY created_at ASC
            """
        )
    ).fetchall()

    conversations: dict[str, dict] = {}
    for row in rows:
        rep_id, _reason, details, email, status, created_at = row
        norm_email = (email or "").strip().lower()
        guest_key = f"email:{norm_email}" if norm_email else f"legacy:{rep_id}"

        raw = (details or "").strip()
        if not raw:
            continue

        parts = raw.split("\n\n[Admin Reply]:")
        first_msg = parts[0].strip()
        extracted_name: str | None = None
        if ":" in first_msg:
            prefix, rest = first_msg.split(":", 1)
            if 0 < len(prefix.strip()) < 45 and not prefix.strip().lower().startswith("http"):
                extracted_name = prefix.strip()
                first_msg = rest.strip() or first_msg

        conv = conversations.get(guest_key)
        if conv is None:
            fallback_name = extracted_name or (norm_email.split("@")[0] if norm_email else "Student")
            conv = {
                "id": uuid.uuid4(),
                "guest_key": guest_key,
                "guest_name": fallback_name,
                "guest_email": norm_email or None,
                "unread_by_admin": 0,
                "messages": [],
                "created_at": created_at,
            }
            conversations[guest_key] = conv
        elif extracted_name and (not conv["guest_name"] or conv["guest_name"] == "Student"):
            conv["guest_name"] = extracted_name

        if first_msg:
            conv["messages"].append(("guest", first_msg, created_at))
            if status == "open":
                conv["unread_by_admin"] += 1

        for reply_part in parts[1:]:
            reply_text = reply_part.strip()
            if reply_text:
                conv["messages"].append(("admin", reply_text, created_at))
                conv["unread_by_admin"] = 0

    for conv in conversations.values():
        if not conv["messages"]:
            continue
        last_sender, last_text, last_at = conv["messages"][-1]
        res = conn.execute(
            sa.text(
                """
                INSERT INTO chat_conversations (
                    id, guest_key, guest_name, guest_email,
                    unread_by_admin, unread_by_guest,
                    last_message_text, last_message_sender, last_message_at, created_at
                ) VALUES (
                    :id, :guest_key, :guest_name, :guest_email,
                    :unread_by_admin, 0,
                    :last_message_text, :last_message_sender, :last_message_at, :created_at
                )
                ON CONFLICT (guest_key) DO NOTHING
                """
            ),
            {
                "id": conv["id"],
                "guest_key": conv["guest_key"],
                "guest_name": conv["guest_name"],
                "guest_email": conv["guest_email"],
                "unread_by_admin": conv["unread_by_admin"],
                "last_message_text": last_text[:300],
                "last_message_sender": last_sender,
                "last_message_at": last_at,
                "created_at": conv["created_at"],
            },
        )
        if res.rowcount:
            for sender, text_val, ts in conv["messages"]:
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO chat_messages (id, conversation_id, sender, text, created_at)
                        VALUES (:id, :conversation_id, :sender, :text, :created_at)
                        """
                    ),
                    {
                        "id": uuid.uuid4(),
                        "conversation_id": conv["id"],
                        "sender": sender,
                        "text": text_val,
                        "created_at": ts,
                    },
                )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS chat_messages")
    op.execute("DROP TABLE IF EXISTS chat_conversations")
