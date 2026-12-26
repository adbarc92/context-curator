"""UserPromptSubmit onload hook (design §6.2): ask the curator for a bge selection; on any
failure, fall back to the in-process stickiness floor (Track A) and (unless 'warming') spawn the
curator. Constructs NO embedder/policy — embedding is the curator's job (round-1 I4)."""
from __future__ import annotations

from context_curator.curator import client, config, runtime
from context_curator.hooks._io import HookResult, log, run_hook
from context_curator.observe.decision_log import record_decision
from context_curator.onload.format import format_block
from context_curator.onload.select import (
    ONLOAD_K,
    ONLOAD_POOL_CHARS,
    ONLOAD_TOKEN_BUDGET,
    stickiness_select,
)
from context_curator.store.interface import Store
from context_curator.store.paths import resolve_db_path

_TITLE = "Relevant context from earlier in this project"


def handle(event: dict, store: Store) -> HookResult:
    prompt = (event.get("prompt") or "").strip()
    if not prompt:
        log("context-curator: onloaded 0 (empty prompt)")
        return HookResult(0)
    if config.CURATOR_ONLOAD_ENABLED:
        try:
            keys = client.request_onload(prompt, k=ONLOAD_K, token_budget=ONLOAD_TOKEN_BUDGET)
        except client.CuratorUnavailable as e:
            if e.respawn:
                runtime.spawn_detached(resolve_db_path())        # fire-and-forget; skip if warming
            keys = []                                            # -> stickiness floor below
    else:
        # Dark default: skip curator discovery, TCP IPC, and detached daemon spawn completely.
        keys = []
    if keys:
        chunks = [c for k in keys if (c := store.retrieve(k)) is not None]  # preserve rank order
        log(f"context-curator: onloaded {len(chunks)} chunk(s) [curator]")
    else:
        # No keys: dark default (flag off), curator down/warming, or empty semantic selection.
        # Prefer indexed, bucket-pruned stickiness_onload on SqliteStore (avoids loading 4 MB
        # of non-selected content and re-tokenizing every turn); fall back to generic Store API.
        if hasattr(store, "stickiness_onload"):
            chunks = store.stickiness_onload(
                prompt,
                k=ONLOAD_K,
                token_budget=ONLOAD_TOKEN_BUDGET,
                pool_chars=ONLOAD_POOL_CHARS,
            )
        else:
            pool = store.live_chunks_for_onload(ONLOAD_POOL_CHARS)
            chunks = stickiness_select(prompt, pool, k=ONLOAD_K,
                                       token_budget=ONLOAD_TOKEN_BUDGET)
        log(f"context-curator: onloaded {len(chunks)} chunk(s) [stickiness]")
    # M6 decision log: source reflects what was ACTUALLY injected (curator keys can be filtered to
    # empty by by_key). Fail-open: observability must never break injection.
    source = "curator" if (keys and chunks) else ("stickiness" if chunks else "none")
    try:
        # Pass a wide slice so secrets straddling char 80 are intact for redaction before truncation
        record_decision(event.get("session_id", "") or "unknown",
                        prompt[:1024], source, [c.key for c in chunks])
    except Exception:
        pass
    block = format_block(chunks, title=_TITLE)
    # format_block returns "" for no chunks; "" or None -> None suppresses the inject entirely
    return HookResult(0, additional_context=block or None)


def main() -> None:
    run_hook(handle, needs_store=True, fail_label="onload")


if __name__ == "__main__":
    main()
