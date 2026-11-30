"""Two posts a day for the public Telegram channel.

One post is about a university course (for example BCA at Rajasthan University) and one about an exam or board. The language
model writes the introduction and the study tips; the headline, the figures, the list of semesters and the link come from the
database and are put in by code, so a post can never carry a wrong address or a made-up number. A page already posted in the
last COOLDOWN_DAYS days is not posted again.
"""

from __future__ import annotations

import html
import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import Setting
from app.outreach.facts import Target, course_targets, exam_targets
from app.services import llm

log = logging.getLogger(__name__)
STATE_KEY = "outreach_state"
COOLDOWN_DAYS = 30

SYSTEM = (
    "You write for 'Notes & Papers', a free website of previous year question papers for Indian university and board students. "
    "Write warm, clear, practical English in simple words, in correct English spelling. Do not write Hindi or romanised Hindi. "
    "Use ONLY the facts you are given. Never invent numbers, dates, features or links, and never write a web address. "
    "No hashtags, no emojis, no markdown, no HTML."
)


async def _state(session: AsyncSession) -> dict:
    row = await session.get(Setting, STATE_KEY)
    return row.value if row and isinstance(row.value, dict) else {}


async def _save_state(session: AsyncSession, state: dict) -> None:
    stmt = insert(Setting).values(key=STATE_KEY, value=state)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": stmt.excluded.value}))
    await session.commit()


def _recent(state: dict, url: str) -> bool:
    when = (state.get("posted") or {}).get(url)
    return bool(when) and datetime.fromisoformat(when) > datetime.now(UTC) - timedelta(days=COOLDOWN_DAYS)


def _pick(targets: list[Target], state: dict) -> Target | None:
    fresh = [t for t in targets if not _recent(state, t.url)]
    # The most wanted pages first: downloads count most, then how many papers there are.
    return max(fresh, key=lambda t: (t.downloads, t.papers), default=None)


def _facts(t: Target) -> str:
    lines = [f"Page: {t.title}", f"Type: {'a university course' if t.kind == 'course' else 'an exam or board'}", f"Papers available: {t.papers}"]
    if t.year_min and t.year_max:
        lines.append(f"Years covered: {t.year_min} to {t.year_max}")
    if t.parts:
        lines.append("Papers by part: " + "; ".join(f"{label}: {n}" for label, n in t.parts[:12]))
    return "\n".join(lines)


async def _write(t: Target) -> tuple[str, list[str]]:
    prompt = (
        f"Facts:\n{_facts(t)}\n\n"
        "Write the text of a Telegram post that invites students to open this page. Return JSON with two keys: "
        '"intro" (90 to 130 words, two short paragraphs separated by a blank line: who this is for and why previous year papers help) and '
        '"tips" (an array of exactly 3 short study tips, each under 18 words, specific to this course or exam).'
    )
    try:
        data = await llm.generate_json(SYSTEM, prompt, max_tokens=700)
        intro, tips = str(data.get("intro", "")).strip(), [str(x).strip() for x in data.get("tips", []) if str(x).strip()][:3]
        if len(intro) >= 60 and tips:
            return intro, tips
    except llm.LlmUnavailable as e:
        log.warning("the model did not answer (%s): using the plain wording", e)
    what = "this course" if t.kind == "course" else "this exam"
    return (
        f"Preparing for {t.title}? Solving previous year question papers is the quickest way to learn what is asked, how marks are "
        f"divided and how much time each question needs.\n\nWe have collected {t.papers} papers for {what}, ready to download.",
        ["Solve one paper in the exact time given.", "Mark the questions that repeat across years.", "Revise the weak topics the same day."],
    )


def compose(t: Target, intro: str, tips: list[str]) -> str:
    e = html.escape
    out = [f"\U0001F4DA <b>{e(t.title)} \u2014 previous year papers</b>", "", e(intro), ""]
    if t.parts:
        out.append("\U0001F4CC <b>What you will find</b>")
        out += [f"\u2022 {e(label)} \u2014 {n} paper{'s' if n != 1 else ''}" for label, n in t.parts[:10]]
        out.append("")
    span = f" from {t.year_min} to {t.year_max}" if t.year_min and t.year_max and t.year_min != t.year_max else ""
    out.append(f"\U0001F5D3 {t.papers} papers{span}, free to download")
    out += ["", "\U0001F4A1 <b>Study tips</b>"] + [f"\u2022 {e(x)}" for x in tips] + [""]
    out.append(f'\U0001F449 <a href="{e(t.url, quote=True)}">Download {e(t.title)} papers</a>')
    return "\n".join(out)


async def _send(text: str) -> bool:
    s = get_settings()
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(
            f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
            json={"chat_id": s.telegram_promo_channel, "text": text, "parse_mode": "HTML", "disable_web_page_preview": False},
        )
    if not r.is_success:
        log.warning("telegram refused the post: %s %s", r.status_code, r.text[:200])
    return r.is_success


async def run(session: AsyncSession, *, apply: bool = False, count: int = 2, log_fn=print) -> int:
    """Write (and with apply=True send) `count` posts: a course first, then an exam. Returns how many were sent or written."""
    s = get_settings()
    if apply and not (s.telegram_bot_token and s.telegram_promo_channel):
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN and TELEGRAM_PROMO_CHANNEL to post.")
    state = await _state(session)
    pools = [await course_targets(session), await exam_targets(session)]
    done = 0
    for i in range(count):
        t = _pick(pools[i % 2], state) or _pick(pools[(i + 1) % 2], state)
        if t is None:
            log_fn(f"nothing new to post (every page was posted in the last {COOLDOWN_DAYS} days)")
            break
        intro, tips = await _write(t)
        text = compose(t, intro, tips)
        log_fn(f"--- post {i + 1}: {t.title} ({len(text)} characters)\n{text}\n")
        if apply:
            if not await _send(text):
                log_fn("the post was not accepted by Telegram; stopping")
                break
            state.setdefault("posted", {})[t.url] = datetime.now(UTC).isoformat()
            await _save_state(session, state)
        else:
            state.setdefault("posted", {})[t.url] = datetime.now(UTC).isoformat()  # so the dry run shows two different pages
        done += 1
    return done
