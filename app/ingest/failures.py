"""Why a paper failed to brand, and whether trying again can help.

A failure is one of two kinds:
  - dead: the source file itself is gone or unusable (404, not a PDF, corrupt). Trying again never helps; the paper is
    flagged `missing_from_source` and left for review.
  - temporary: our side or the network had a bad moment (database deadlock, timeout, the source site answering 5xx or
    429, a dropped connection, storage hiccup). The same paper usually works a little later.

The crawler retries temporary failures straight away (a few times, with a short pause) and again on later nights, up to
MAX_ATTEMPTS in all, so one bad moment never leaves a paper stuck for good.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

MAX_ATTEMPTS = 5  # nights (or runs) a paper may fail with temporary errors before it is left alone for review
RETRY_AFTER = timedelta(hours=3)  # a failed paper is not tried again before this much time has passed
IMMEDIATE_TRIES = 3  # attempts inside one run
PAUSES = (2.0, 6.0)  # seconds to wait between those attempts

_DEAD_MARKERS = (
    "http 404",
    "http 410",
    "not return a pdf",
    "not a real paper",
    "fzerror",
    "not a dict",
    "not a readable pdf",
    "password protected",
    "no pages",
    "corrupt pdf",
    "corrupted pdf",
    "footer missing on all",
)

_TEMPORARY_MARKERS = (
    "deadlock",
    "timeout",
    "timed out",
    "connection",
    "temporarily",
    "too many requests",
    "http 429",
    "http 500",
    "http 502",
    "http 503",
    "http 504",
    "http 520",
    "http 521",
    "http 522",
    "http 523",
    "http 524",
    "dbapierror",
    "operationalerror",
    "interfaceerror",
    "serialization",
    "could not serialize",
    "pool",
    "ssl",
    "reset by peer",
    "broken pipe",
    "service unavailable",
    "slow down",
)


#: The same list as a database regular expression, so the nightly selection only picks papers whose last error was temporary.
TEMPORARY_REGEX = "(" + "|".join(re.escape(m) for m in _TEMPORARY_MARKERS) + ")"


def is_dead_source(error: str) -> bool:
    """The source file is gone or unusable: never worth retrying."""
    e = str(error).lower()
    return any(m in e for m in _DEAD_MARKERS)


def is_temporary(error: str | BaseException) -> bool:
    """A moment's trouble, not a property of the paper."""
    text = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
    e = text.lower()
    if is_dead_source(e):
        return False
    return any(m in e for m in _TEMPORARY_MARKERS) or isinstance(error, (TimeoutError, ConnectionError, OSError))


def retry_cutoff_iso() -> str:
    """Papers that failed before this moment may be tried again (same text format as `failed_at`, so it sorts correctly)."""
    return (datetime.now(UTC) - RETRY_AFTER).isoformat(timespec="seconds")
