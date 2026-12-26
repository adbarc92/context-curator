"""Canonical 'tool result -> chunk' mapping (design §3.2). Used by live hooks AND
offline replay (via replay/ingest.py), so there is one source of truth."""
from __future__ import annotations

from collections.abc import Iterable
from hashlib import sha1

from context_curator.entities import entity_tags
from context_curator.keys import scoped_capture_key
from context_curator.store.interface import Store

CAPTURE_MAX_CONTENT = 32_768  # characters (len-based); oversized content is head-truncated + marked


def capture_tool_result(store: Store, *, session_id: str, tool_name: str, content: str,
                        error: bool = False, call_id: str | None = None,
                        ordinal: int | None = None, ttl_s: int | None = None,
                        max_content: int | None = None,
                        entities: Iterable[str] | None = None) -> str | None:
    """Returns the written key, or None if skipped. `max_content` truncates oversized
    content; it is None on the replay path so replay stays structurally byte-identical.
    `entities` (canonical file paths, live path only) become `entity:<path>` tags after the tool
    tag; the stickiness onload ranker reads them (Track A, design D1)."""
    if error:
        return None
    if ordinal is not None and call_id is not None:
        suffix = f"{ordinal:06d}:{call_id}"
    elif call_id:
        suffix = call_id
    else:
        suffix = sha1(content.encode("utf-8")).hexdigest()[:12]
    if max_content is not None and len(content) > max_content:
        content = content[:max_content] + "\n…[truncated]"
    key = scoped_capture_key(store, f"session:{session_id}:tool:{suffix}")
    tags = [tool_name.lower(), *entity_tags(entities or ())]
    store.store(key, content, tags=tags, source=f"tool:{tool_name}",
                provenance=session_id or "unknown-session", ttl_s=ttl_s)
    return key
