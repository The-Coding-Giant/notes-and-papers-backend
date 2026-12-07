"""A very small client for the language model (Google Gemini, free tier). One request, a timeout, a clear failure.

Used only by the daily outreach job (app/outreach) and never on a visitor's request, so it adds no load to the website.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging

import httpx

from app.core.config import get_settings

log = logging.getLogger(__name__)
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class LlmUnavailable(RuntimeError):
    pass


async def generate(
    system: str, prompt: str, *, json_output: bool = False, max_tokens: int = 900, temperature: float = 0.7, pdf: bytes | None = None
) -> str:
    """The model's answer as text (a JSON string when json_output). Raises LlmUnavailable on any problem."""
    s = get_settings()
    if not s.gemini_api_key:
        raise LlmUnavailable("GEMINI_API_KEY is not set")
    body: dict = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}] + (
            [{"inline_data": {"mime_type": "application/pdf", "data": base64.b64encode(pdf).decode()}}] if pdf else [])}],
        "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
    }
    if json_output:
        body["generationConfig"]["responseMimeType"] = "application/json"
    try:
        async with httpx.AsyncClient(timeout=90 if pdf else 40) as c:
            for wait in (4, 12, 30, None):  # the free service is sometimes busy (503) or rate limited (429): wait and try again
                r = await c.post(URL.format(model=s.gemini_model), headers={"x-goog-api-key": s.gemini_api_key}, json=body)
                if r.status_code not in (429, 500, 503) or wait is None:
                    break
                await asyncio.sleep(wait)
        r.raise_for_status()
        parts = r.json()["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts).strip()
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
        code = getattr(getattr(e, "response", None), "status_code", "")
        log.warning("language model request failed: %s %s", type(e).__name__, code)
        raise LlmUnavailable(f"{type(e).__name__} {code}".strip()) from None


async def generate_json(system: str, prompt: str, **kw) -> dict:
    text = await generate(system, prompt, json_output=True, **kw)
    try:
        data = json.loads(text)
    except ValueError:
        raise LlmUnavailable("the answer was not valid JSON") from None
    if not isinstance(data, dict):
        raise LlmUnavailable("the answer was not a JSON object")
    return data
