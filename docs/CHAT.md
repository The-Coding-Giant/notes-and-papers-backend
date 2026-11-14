# Support chat

Chat requires an authenticated, non-suspended account. The following routes use `get_current_user`:

- `GET /api/v1/chat`: read the account's conversation (`mark_read=true` acknowledges displayed replies).
- `POST /api/v1/chat/messages`: send `{ "text": "..." }`.
- `POST /api/v1/chat/read`: acknowledge replies in the account's conversation.
- `POST /api/v1/contact` and `GET /api/v1/contact/my`: compatibility paths into the same account conversation.

Conversation ownership is the unique `guest_key = user:<account UUID>`. The column and response field names remain compatible with migration 0008; no new migration is needed. Name and email come from the authenticated account, never from request identity fields. Email and guest ID query parameters cannot select another conversation.

Legacy `email:*` and `guest:*` threads remain available to staff. They are not automatically linked to accounts: their old identity fields were self-reported. Existing users start an account-owned thread on their next message.

Staff chat endpoints require an admin or moderator role. Replies and deletion are audited. A unique upsert and row locks serialize conversation creation, sends, replies and read-counter changes. Student sends do not clear unread replies. Whitespace-only messages are rejected; messages and staff replies are limited to 2,000 characters.

The website gates the composer behind login, returns to the original page with chat open after login, and resets private state on account changes. Polling pauses in hidden tabs, and replies are acknowledged only when chat is open and visible. Pending sends are protected from stale poll responses.

## Verification (2026-11-14)

Checked against an isolated PostgreSQL 17 instance using ASGI HTTP requests, real JWT verification and fixture account/role cache entries:

- Anonymous and invalid-token requests rejected, including contact compatibility paths.
- Cross-account history and read attempts isolated; forged body identity ignored.
- Legacy email threads not claimed by new account threads.
- Staff-only listing, replies, read receipts and deletion; reply/delete audit rows persisted.
- Ten concurrent first messages created one thread and ten unread messages.
- Five concurrent staff replies preserved every reply and unread increment.
- Blank/oversized messages rejected; deletion cascaded to messages.

Frontend rendered-state checks covered the login gate, loading gate, return link and signed-in composer. Backend Ruff, changed-file frontend lint and frontend typecheck passed. These checks did not exercise a real browser or production deployment. The temporary database was stopped after verification.
