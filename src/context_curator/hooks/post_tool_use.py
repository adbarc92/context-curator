"""PostToolUse capture hook (design §3.4). Field names pinned against a real payload."""
from __future__ import annotations

import json

from context_curator.capture.file_ledger import capture_file_write
from context_curator.capture.tool_result import CAPTURE_MAX_CONTENT, capture_tool_result
from context_curator.entities import entities_from_args
from context_curator.guard.config import CAPTURE_TTL_S, load_config
from context_curator.guard.secrets import redact_secrets
from context_curator.hooks._io import HookResult, run_hook
from context_curator.store.interface import Store

_WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}


def handle(event: dict, store: Store) -> HookResult:
    tool_name = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}
    session_id = event.get("session_id", "")
    # Claude Code sends `tool_use_id`; `call_id` is the legacy/test name. Without either the key
    # falls back to a content hash, which collapses identical re-reads into one row.
    call_id = event.get("tool_use_id") or event.get("call_id")

    if tool_name in _WRITE_TOOLS and isinstance(tool_input, dict):
        write_path = tool_input.get("file_path") or tool_input.get("notebook_path")
        if write_path:
            capture_file_write(store, session_id=session_id, tool_name=tool_name,
                               path=write_path, ttl_s=CAPTURE_TTL_S)

    resp = event.get("tool_response")
    if resp is not None:
        content = resp if isinstance(resp, str) else json.dumps(resp, sort_keys=True)
        cfg = load_config()
        # Single-pass redaction on bounded capture window + 1 KiB guard so secrets straddling
        # CAPTURE_MAX_CONTENT are redacted without scanning 256 KiB twice.
        was_long = len(content) > CAPTURE_MAX_CONTENT
        scan_limit = CAPTURE_MAX_CONTENT + 1024
        window = content[:scan_limit] if len(content) > scan_limit else content
        content = redact_secrets(window, cfg.secret_patterns)
        if was_long or len(content) > CAPTURE_MAX_CONTENT:
            content = content[:CAPTURE_MAX_CONTENT] + "\n…[truncated]"
        capture_tool_result(store, session_id=session_id, tool_name=tool_name or "tool",
                            content=content, call_id=call_id, ordinal=None,
                            ttl_s=CAPTURE_TTL_S, max_content=None,
                            entities=entities_from_args(tool_input))
    return HookResult(0)


def main() -> None:
    run_hook(handle, needs_store=True)


if __name__ == "__main__":
    main()
