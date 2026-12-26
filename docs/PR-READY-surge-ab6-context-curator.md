# PR-READY — Surge Wave AB6 (`context-curator`)

- **Branch:** `feat/surge-ab6-v2` (branched from `feat/w7-hardening` `4633eab`, base `5ad834f`)
- **Worktree:** `E:\MajorProjects\INFRASTRUCTURE\context-curator-wt\surge-ab6-v2`
- **Scope:** M1 adversarial security/hook/concurrency hardening, M2 `perf-audit` ratchet + Atlas v2 verification, M3 fresh-context adversarial pre-review & full remediation.

## Summary of Changes

### M1 — Security, Hook & Concurrency Hardening
- **`src/context_curator/hooks/pre_tool_use.py`**
  - Added `_split_punct_token()` to split `shlex` compound punctuation (`\n\n`, `&&\n`, `;\n`, `)>`, `;>`, `&&>`, `)|`, `);`).
  - Added `>&` redirect handling while properly consuming fd-duplication redirects (`>&2`, `2>&1`, `>&-`) and attached fd digits (`2>/dev/null`) without polluting `cleaned` operands; extended `_REDIRECT_FALLBACK` with `&>>|&>|>&`; guarded non-dict/null `tool_input`.
- **`src/context_curator/guard/{config,secrets,paths}.py`**
  - Extended `_GENERIC_SECRET_PAT` and `_AWS_SECRET_PAT` to match JSON-key and JSON-escaped-quote forms (`(?:\\?['"])?`) inside serialized dict `tool_response` payloads; cached compiled regexes with `@lru_cache`.
  - Stripped Windows trailing spaces/dots on path components in `is_sensitive_path()`.
- **`src/context_curator/hooks/{post_tool_use,subagent_stop,_io}.py`**
  - Single-pass bounded redaction on `CAPTURE_MAX_CONTENT + 1024` before truncation in both `post_tool_use` and `subagent_stop` (closes boundary-straddling secret leaks and preserves `\n…[truncated]` even when redaction shrinks length below `CAPTURE_MAX_CONTENT`).
  - `subagent_stop._is_safe_transcript_path()`: checks symlink escape across every ancestor component (rejecting arbitrary root-level symlinks while permitting macOS `/tmp`/`/var`), tolerates Windows AppContainer `PermissionError` on `resolve(strict=True)` via `_resolve_existing()`, and rejects non-dict JSONL lines.
  - `_io.read_event()` rejects non-dict JSON; `run_hook()` closes `SqliteStore` in `finally:`.
- **`src/context_curator/curator/{runtime,client,reconcile,server}.py` & `observe/decision_log.py`**
  - `runtime.py`: `read_runtime()` dict guard, `discover()` safe `pid` (rejecting `bool`/non-int) and `isinstance(started_at, str)` check; cached `kernel32` + `SYNCHRONIZE`/`WaitForSingleObject` in `pid_alive()`.
  - `reconcile.py`: conditional `UPDATE ... WHERE key=? AND seq=? AND content=? AND embedding IS NULL` closes both concurrent rewrite and `evict`+re-`store` `seq` reuse races; `migrate_wrong_dim_once()` safely handles corrupt/non-list embedding JSON.
  - `server.py` & `client.py`: creates parent dir before lock, allocates socket inside `try:`, closes `read_store`/`write_store`/`srv`/`rt`/`lock` in unified `finally:`, calls `conn.shutdown(socket.SHUT_WR)` before `conn.close()` (fixes Windows loopback `WinError 10053`), closes `makefile` handles, and checks `isinstance(..., dict)`.
  - `decision_log.py`: falls back to `DEFAULT_SECRET_PATTERNS` if `load_config()` fails, checks symlinks on dir/file, and returns `[]` for `_tail_lines(..., 0)`.
- **`src/context_curator/store/sqlite_store.py` & `hooks/user_prompt_submit.py`**
  - Serialized all `self._conn` access with `threading.RLock()` (eliminates multi-threaded write loss) + cold-start WAL retry loop.
  - Schema v4 (`dl`, `content_len`, partial `idx_chunks_unindexed`, covering `idx_chunks_onload`) with clean v2/v3 -> v4 upgrade path (`_BASE_DDL` -> `PRAGMA table_info` + `ALTER TABLE` -> `_V4_INDEX_DDL`).
  - `stickiness_onload()` runs inside a single WAL MVCC `BEGIN` read snapshot, scans `idx_chunks_onload` (avoiding 8 KB embedding overflow pages), prunes by `refetch_counts` bucket, fetches `content` lazily, computes exact `df`/`tf` in C via `set.intersection` (eliminating multi-million-row inverted-index write amplification), and lazily exact-sorts `tail` on spillover for 100% IEEE-754 parity with `stickiness_select`.

### M2 — `perf-audit` Benchmark & Atlas v2 Evidence
- `scripts/bench_hotpaths.py`:
  - `ups_short_2000_chunks_384d_ms`: **127.05 ms** (<300 ms ceiling)
  - `ups_long_3000w_2000_chunks_384d_ms`: **227.33 ms** (vs `593.78 ms` raw BM25 — 2.6× faster end-to-end)
  - `post_tool_use_200_writes_ms`: **165.29 ms** (0.83 ms/write)
  - `sqlite_store_open_x20_ms`: **84.77 ms** · `pid_alive_current_pid_ms`: **0.0083 ms** · `dark_curator_spawn_calls`: **0**
- `tests/test_hooks_onload_smoke.py` (including 6,000-chunk `test_onload_latency_ceiling_oversized_store`): **8/8 passed in 55.13 s** (`oversized_store` 16.71 s vs 99 min with inverted-index write amplification — **355× faster**).
- Atlas v2:
  - `node .atlas/atlas.mjs map` -> 11 modules, 0 unmapped
  - `node .atlas/atlas.mjs lint` -> `lint: ok`
  - `node .atlas/atlas.mjs gates run --where ci` + `parity` -> `E-level: E0  ratio: 0.67` (3/3 gates pass)
  - `node .atlas/atlas.mjs check formchange --base 5ad834f` -> `formchange: ok`

### M3 — Fresh-Context Adversarial Pre-Review (`943c4394`)
- Found and fixed 1 P0 (v2/v3 -> v4 schema migration crash running v4 indexes before `ALTER TABLE`), 6 P1s (`PreToolUse` `>&2`/`2>&1`/`2>/dev/null` bypass; JSON-escaped key secrets in dict `tool_response`; `stickiness_onload` WAL MVCC snapshot + `row is None` guard; backfill race eliminated via atomic `UPDATE` + `chunk_terms` deletion; lazy exact-BM25 `tail` spillover parity; full ancestor symlink-escape check in `subagent_stop`), and 4 P2s (`reconcile_once` `AND content = ?`; `post_tool_use` `was_long` truncation marker; `server.py` `srv` init inside `try:` + `_REDIRECT_FALLBACK` + `discover()` `started_at` type check; Atlas-gated tests added in `test_tenant_isolation.py` and `test_onload_select.py`).

## Fresh Verification Evidence (Exit 0)
- `ruff check --no-cache .`: All checks passed (0 errors)
- `pytest -p no:cacheprovider -q`: 100% pass (all 505 collected tests, 0 failures, incl. `test_surge_ab6_hardening.py` & `test_atlas_sabotage.py`)
- `scripts/bench_hotpaths.py` + Atlas v2 `map`/`lint`/`gates run`/`parity`/`formchange`: exit 0
