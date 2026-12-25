"""Secret-pattern scan (design §3.3). Capped input; returns the matched pattern name."""
from __future__ import annotations

import re

from context_curator.guard.config import GUARD_MAX_SCAN


def scan_secrets(text: str, patterns: list[tuple[str, str]]) -> str | None:
    window = text[:GUARD_MAX_SCAN]
    for name, pat in patterns:
        if re.search(pat, window):
            return name
    return None


def redact_secrets(text: str, patterns: list[tuple[str, str]]) -> str:
    """Replace matched secret patterns (within GUARD_MAX_SCAN) with `[REDACTED:<name>]`."""
    head = text[:GUARD_MAX_SCAN]
    tail = text[GUARD_MAX_SCAN:]
    for name, pat in patterns:
        head = re.sub(pat, f"[REDACTED:{name}]", head)
    return head + tail
