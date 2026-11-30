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
    "You are an expert academic advisor writing for 'Notes & Papers' (notesandpapers.in), India's leading platform "
    "for 100% free previous year university and board question papers. "
    "Write in an inspiring, energetic, student-centric tone. Speak directly to Indian students preparing for semester/board exams. "
    "Do NOT use robotic openings like 'Hello students' or 'If you are preparing...'. "
    "IMPORTANT: Never confuse the total paper count with calendar years (e.g. 1993 papers is a count of documents, not the year 1993). "
    "Never invent exam dates, links, or features not in the facts. Plain text only in the JSON fields."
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
    lines = [
        f"Target Title: {t.title}",
        f"Category: {'University Degree Course' if t.kind == 'course' else 'Board / Competitive Exam'}",
        f"Total Available PDF Papers: {t.papers} (Note: This is the quantity of PDF files, NOT a calendar year)",
    ]
    if t.year_min and t.year_max:
        if t.year_min == t.year_max:
            lines.append(f"Exam Session: {t.year_min}")
        else:
            lines.append(f"Exam Years Covered: {t.year_min} to {t.year_max}")
    if t.parts:
        lines.append("Included Sections / Semesters: " + "; ".join(f"{label} ({n} papers)" for label, n in t.parts[:10]))
    return "\n".join(lines)


async def _write(t: Target) -> tuple[str, list[str]]:
    prompt = (
        f"Verified Database Facts:\n{_facts(t)}\n\n"
        "Write content for a Telegram channel post that motivates and guides students preparing for this course or exam. "
        "Return JSON with two keys:\n"
        '1. "hook": 50 to 80 words (two brief, punchy paragraphs). Highlight why previous year question papers (PYQs) are the #1 proven '
        'strategy to crack this specific exam (spotting recurring unit questions, understanding mark weightage, and scoring 80%+ without stress). '
        'Make it motivating and tailored to students studying this subject.\n'
        '2. "tips": exactly 3 practical, high-value study hacks or exam tips tailored to this course or exam (each tip between 12 and 22 words, '
        'e.g. focusing on high-weightage chapters, time management per section, answer presentation, or revision cycles).'
    )
    try:
        data = await llm.generate_json(SYSTEM, prompt, max_tokens=700)
        hook, tips = str(data.get("hook", "")).strip(), [str(x).strip() for x in data.get("tips", []) if str(x).strip()][:3]
        if len(hook) >= 40 and tips:
            return hook, tips
    except llm.LlmUnavailable as e:
        log.warning("the model did not answer (%s): using the plain wording", e)
    what = "this course" if t.kind == "course" else "this exam"
    years_text = f" from {t.year_min} to {t.year_max}" if t.year_min and t.year_max and t.year_min != t.year_max else ""
    return (
        f"Practicing previous year question papers is the single most effective way to prepare for {t.title}. "
        f"It reveals exactly how marks are allocated, which units carry maximum weightage, and where examiners repeat core concepts.\n\n"
        f"We have catalogued {t.papers} original papers{years_text} for {what}, completely free and ready to download in high quality.",
        [
            "Solve papers under timed exam conditions to master writing speed and answer presentation.",
            "Analyze the past 5 years first to identify frequently repeated questions and compulsory topics.",
            "Review your weak scoring areas and revise high-weightage formulas or theory immediately.",
        ],
    )


def compose(t: Target, hook: str, tips: list[str]) -> str:
    e = html.escape
    title = e(t.title)
    url = e(t.url, quote=True)

    out = [
        f"🎯 <b>{title.upper()} — PREVIOUS YEAR PAPERS ARCHIVE</b>",
        "<i>Free Download • Clean PDFs with Watermarks & Cover Pages</i>",
        "",
        e(hook),
        "",
        "📊 <b>Collection Highlights:</b>",
    ]
    if t.year_min and t.year_max and t.year_min != t.year_max:
        out.append(f"• <b>Exam Sessions:</b> {t.year_min} – {t.year_max}")
    elif t.year_min:
        out.append(f"• <b>Exam Session:</b> {t.year_min}")
    out.append(f"• <b>Total Available:</b> {t.papers} Original Papers (100% Free)")

    if t.parts:
        out.append("")
        label_kind = "Included Semesters & Years" if t.kind == "course" else "Included Classes & Sections"
        out.append(f"📁 <b>{label_kind}:</b>")
        for label, n in t.parts[:8]:
            out.append(f"  ▫️ {e(label)}: {n} paper{'s' if n != 1 else ''}")
        if len(t.parts) > 8:
            remaining = sum(n for _, n in t.parts[8:])
            out.append(f"  ▫️ <i>+ {len(t.parts) - 8} more sections ({remaining} papers)</i>")

    if tips:
        out.append("")
        out.append("💡 <b>High-Scoring Exam Strategy:</b>")
        for tip in tips:
            out.append(f"  ✅ {e(tip)}")

    out.append("")
    out.append(f'📥 <b><a href="{url}">👉 Tap Here to Download All {title} Papers (PDF)</a></b>')
    out.append("")
    out.append("─────────────────────")
    out.append("📢 <i>Share this with your classmates & study groups!</i>")
    out.append("📲 <b>Join @notes_and_papers for daily papers & exam updates.</b>")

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
