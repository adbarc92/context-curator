"""Secret-pattern scan (design §3.3). Capped input; returns the matched pattern name."""
from __future__ import annotations

import re
from functools import lru_cache

from context_curator.guard.config import GUARD_MAX_SCAN


@lru_cache(maxsize=256)
def _compile_pattern(pat: str) -> re.Pattern[str] | None:
    try:
        return re.compile(pat)
    except re.error:
        return None


def scan_secrets(text: str, patterns: list[tuple[str, str]]) -> str | None:
    if not isinstance(text, str) or not text:
        return None
    window = text[:GUARD_MAX_SCAN]
    for name, pat in patterns:
        compiled = _compile_pattern(pat)
        if compiled is not None and compiled.search(window):
            return name
    return None


def redact_secrets(text: str, patterns: list[tuple[str, str]]) -> str:
    """Replace matched secret patterns (within GUARD_MAX_SCAN) with `[REDACTED:<name>]`."""
    if not isinstance(text, str) or not text:
        return ""
    head = text[:GUARD_MAX_SCAN]
    tail = text[GUARD_MAX_SCAN:]
    for name, pat in patterns:
        compiled = _compile_pattern(pat)
        if compiled is not None:
            head = compiled.sub(f"[REDACTED:{name}]", head)
    return head + tail
