"""SubagentStop capture hook (design §3.4 / I1). The payload exposes a transcript path,
NOT a structured summary schema — so we read the subagent's final assistant text."""
from __future__ import annotations

import json
import os
from pathlib import Path

from context_curator.capture.subagent import capture_subagent_summary
from context_curator.capture.tool_result import CAPTURE_MAX_CONTENT
from context_curator.guard.config import CAPTURE_TTL_S, load_config
from context_curator.guard.paths import is_sensitive_path
from context_curator.guard.secrets import redact_secrets
from context_curator.hooks._io import HookResult, run_hook
from context_curator.store.interface import Store

MAX_TRANSCRIPT_BYTES = 2 * 1024 * 1024
_POSIX_SYSTEM_SYMLINKS = frozenset({"/tmp", "/var"})


def _resolve_existing(p: Path) -> Path | None:
    """Resolve an existing path, tolerating Windows sandbox WinError 5 on GetFinalPathName."""
    try:
        return p.resolve(strict=True)
    except PermissionError:
        if not p.exists():
            return None
        return Path(os.path.realpath(str(p)))
    except OSError:
        return None


def _is_safe_transcript_path(tp: str) -> Path | None:
    """Validate `transcript_path`: reject path traversal (`..`), sensitive targets/symlinks,
    symlink escapes at any path component, and non-regular files."""
    if not isinstance(tp, str) or not tp:
        return None
    raw = Path(tp)
    if ".." in raw.parts:
        return None
    cfg = load_config()
    if is_sensitive_path(tp, cfg.sensitive_globs):
        return None
    resolved = _resolve_existing(raw)
    if resolved is None:
        return None
    if is_sensitive_path(str(resolved), cfg.sensitive_globs):
        return None
    # Check every component from leaf up to root for symlink escape (not just leaf/parent).
    for candidate in (raw, *raw.parents):
        if candidate.parent == candidate:
            break
        try:
            is_link = candidate.is_symlink()
        except OSError:
            return None
        if not is_link:
            continue
        parent = candidate.parent
        # Top-level symlink directly under root (e.g. `/link_dir/file`): allow only macOS
        # system links (`/tmp`, `/var`), rejecting arbitrary root-level symlinks whose
        # parent is `/` (where `is_relative_to("/")` would be trivially True).
        if parent.parent == parent:
            if os.name == "posix" and str(candidate) in _POSIX_SYSTEM_SYMLINKS:
                continue
            return None
        anchor = _resolve_existing(parent)
        if anchor is None or not resolved.is_relative_to(anchor):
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
        if not isinstance(rec, dict):
            continue
        if rec.get("type") == "assistant":
            msg = rec.get("message")
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if isinstance(content, list):
                t = "".join(
                    b.get("text", "")
                    for b in content
                    if (
                        isinstance(b, dict)
                        and b.get("type") == "text"
                        and isinstance(b.get("text"), str)
                    )
                )
                if t:
                    text = t            # keep overwriting -> ends on the last one
    return text


def handle(event: dict, store: Store) -> HookResult:
    summary = extract_summary(event)
    if summary:
        was_long = len(summary) > CAPTURE_MAX_CONTENT
        # Redact BEFORE truncating so secrets straddling CAPTURE_MAX_CONTENT cannot leak a prefix.
        window = summary[:CAPTURE_MAX_CONTENT + 1024] if was_long else summary
        summary = redact_secrets(window, load_config().secret_patterns)
        if was_long or len(summary) > CAPTURE_MAX_CONTENT:
            summary = summary[:CAPTURE_MAX_CONTENT] + "\n…[truncated]"
    subagent_id = event.get("session_id", "") or "unknown-subagent"
    capture_subagent_summary(store, subagent_id=subagent_id, summary=summary,
                             ttl_s=CAPTURE_TTL_S)
    return HookResult(0)


def main() -> None:
    run_hook(handle, needs_store=True)


if __name__ == "__main__":
    main()
