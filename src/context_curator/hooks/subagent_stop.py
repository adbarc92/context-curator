"""SubagentStop capture hook (design §3.4 / I1). The payload exposes a transcript path,
NOT a structured summary schema — so we read the subagent's final assistant text."""
from __future__ import annotations

import json
from pathlib import Path

from context_curator.capture.subagent import capture_subagent_summary
from context_curator.capture.tool_result import CAPTURE_MAX_CONTENT
from context_curator.guard.config import CAPTURE_TTL_S, load_config
from context_curator.guard.paths import is_sensitive_path
from context_curator.guard.secrets import redact_secrets
from context_curator.hooks._io import HookResult, run_hook
from context_curator.store.interface import Store

MAX_TRANSCRIPT_BYTES = 2 * 1024 * 1024


def _is_safe_transcript_path(tp: str) -> Path | None:
    """Validate `transcript_path`: reject path traversal (`..`), sensitive targets/symlinks,
    symlink escapes outside the transcript's parent directory, and non-regular files."""
    if not isinstance(tp, str) or not tp:
        return None
    raw = Path(tp)
    if ".." in raw.parts:
        return None
    cfg = load_config()
    if is_sensitive_path(tp, cfg.sensitive_globs):
        return None
    if raw.is_symlink():
        try:
            resolved = raw.resolve(strict=True)
            parent_resolved = raw.parent.resolve(strict=True)
        except OSError:
            return None
        if not resolved.is_relative_to(parent_resolved):
            return None
    else:
        try:
            resolved = raw.resolve(strict=True)
        except OSError:
            return None
    if not resolved.is_file():
        return None
    return resolved


def extract_summary(event: dict) -> str:
    """Last assistant text message in the transcript, or '' if unavailable or unsafe."""
    tp = event.get("transcript_path")
    path = _is_safe_transcript_path(tp) if tp else None
    if path is None:
        return ""
    try:
        if path.stat().st_size > MAX_TRANSCRIPT_BYTES:
            return ""
        with path.open("rb") as f:
            blob = f.read(MAX_TRANSCRIPT_BYTES + 1)
    except OSError:
        return ""
    if len(blob) > MAX_TRANSCRIPT_BYTES:
        return ""
    text = ""
    for line in blob.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("type") == "assistant":
            content = (rec.get("message") or {}).get("content")
            if isinstance(content, list):
                t = "".join(b.get("text", "") for b in content if b.get("type") == "text")
                if t:
                    text = t            # keep overwriting -> ends on the last one
    return text


def handle(event: dict, store: Store) -> HookResult:
    summary = extract_summary(event)
    if summary:
        if len(summary) > CAPTURE_MAX_CONTENT:
            summary = summary[:CAPTURE_MAX_CONTENT] + "\n…[truncated]"
        summary = redact_secrets(summary, load_config().secret_patterns)
    subagent_id = event.get("session_id", "") or "unknown-subagent"
    capture_subagent_summary(store, subagent_id=subagent_id, summary=summary,
                             ttl_s=CAPTURE_TTL_S)
    return HookResult(0)


def main() -> None:
    run_hook(handle, needs_store=True)


if __name__ == "__main__":
    main()
