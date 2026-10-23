from __future__ import annotations

import re
import unicodedata


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def clip(text: str, max_len: int) -> str:
    """Cut to a character budget on a word boundary where possible."""
    text = " ".join(text.split())
    if len(text) <= max_len:
        return text
    cut = text[: max_len - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > max_len * 0.6 else cut).rstrip() + "…"
