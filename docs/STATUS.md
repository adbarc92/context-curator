# ContextCurator — Status

Updated: 2026-12-25 · Branch: `feat/w7-hardening` (base `5ad834f`, `v0.0.2`)

## Current State
- **M0–M7 shipped (`v0.0.2`):** SQLite-backed MCP server (`cc-mcp`), five Claude Code hooks (`cc-hook-*` as Windows `gui-scripts`), guardrails, decision log (`cc-inspect`), statusline (`cc-statusline`), and plugin manifests.
- **Live onload ranker (Track A, PR #17):** Refetch stickiness with bit-identical BM25 tie-break (`onload/stickiness.py`, `bm25.py`). Semantic/bge curator remains dark by default (`CC_CURATOR_ONLOAD=0`).
- **Wave 7 hardening & perf-audit (`feat/w7-hardening`):**
  - **Hot-path perf:** SQLite `seq DESC` & `expires_at` indexes + `PRAGMA user_version` schema fast-path + `synchronous=NORMAL`; column-projected streaming `live_chunks_for_onload(pool_chars)` skipping 8 KB embeddings and Pydantic validation; dark-curator short-circuit (0 daemon spawns / 0 IPC); Win32 `OpenProcess` `pid_alive` (no `tasklist.exe` spawn); lazy `SqliteStore`/`pydantic` imports in `hooks/_io.py`; verified `bm25.py` bit-identity with zero regressions.
  - **Security & privacy hardening:** Write/evict/pin tenant scope enforcement across store, hooks (`CC_ALLOWED_PREFIX`), and curator; SQL `LIKE` wildcard escaping (`ESCAPE '\'`); relative-dir + `realpath` symlink sensitive-path guard; union-only `.claude/cc-guard.json` with malformed-JSON fallback; `shlex` Bash write-target parser + `NotebookEdit` coverage; mutual HMAC curator IPC + 64 KiB `readline` cap + POSIX `0o600` creation; `SubagentStop` traversal/symlink/2 MiB cap; `resolve_db_path` symlink escape check; `PostToolUse` & `decision_log` secret redaction; `capture_tool_result` provenance; 64-char session ID filename cap.
  - **Atlas v2 adopted (shadow mode):** 3 Forms (`tenant-scope`, `pretool-guard-and-hooks`, `ranking-and-bm25-identity`), 3 shadow gates + automated sabotage fixtures (`tests/test_atlas_sabotage.py`), 3 decision records, `docs/SECURITY.md`, and `.agents/skills/verify-context-curator/SKILL.md`.

## Open / Next
- **Morning sweep:** Codex Stage-1 cross-family review + push + PR for `feat/w7-hardening` (see `docs/PR-READY-w7-hardening.md`).
- **Track A confirmatory eval:** Collect >= 45 harvestable main-session transcripts disjoint from the 5 discovery sessions into `src/context_curator/eval/fixtures/_real_local/` and run `uv run python -m context_curator.eval.stickiness`.
- **Upstream issue #12:** Residual Windows console flash on hook/MCP spawn (upstream Claude Code `windowsHide`).
- **Atlas promotion:** After >= 10 clean shadow runs, owner reviews ledger via `node .atlas/atlas.mjs gates status` and promotes gates/checks from `shadow` to `block`.
