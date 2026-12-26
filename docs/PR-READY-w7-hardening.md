# PR Ready — Wave 7 Hardening, Perf-Audit & Atlas v2 Shadow Forms (`feat/w7-hardening`)

**STATUS: NEEDS CODEX STAGE-1 SIGN-OFF + PUSH IN MORNING SWEEP**

- **Worktree:** `E:\MajorProjects\INFRASTRUCTURE\context-curator-wt\w7-hardening`
- **Branch:** `feat/w7-hardening` (base SHA: `5ad834f`)
- **Tier:** Tier 1 (offline code, tests, docs, shadow Atlas Forms/gates; zero live deploys, creds, or branch-protection edits)

---

## 1. Benchmark-Backed Perf-Audit (`scripts/bench_hotpaths.py`)

Frozen deterministic offline workload: 2,000 live chunks + 400 expired chunks in SQLite, each carrying a 384-dim JSON embedding (~8 KB/row), measured BEFORE (`5ad834f`) and AFTER on the exact same script.

| Metric | Before (`5ad834f`) | After (`feat/w7-hardening`) | Speedup / Result |
|---|---:|---:|---|
| `ups_short_2000_chunks_384d_ms` | 627.74 ms | 157.79 ms | **4.0x faster** (under 300ms ceiling) |
| `ups_long_3000w_2000_chunks_384d_ms` | 1,039.52 ms | 642.93 ms | **1.6x faster** (non-BM25 overhead ~425ms -> ~11ms, **38x**) |
| `post_tool_use_200_writes_ms` | 6,783.54 ms | 63.24 ms | **107x faster** |
| `sqlite_store_open_x20_ms` | 1,041.61 ms | 126.96 ms | **8.2x faster** |
| `pre_tool_use_cold_import_ms` | 3,501.19 ms | 250.20 ms | **14.0x faster** (0 `pydantic`/`sqlite3` import) |
| `pid_alive_current_pid_ms` | 3,048.35 ms | 0.20 ms | **15,272x faster** (Win32 `OpenProcess` vs `tasklist.exe`) |
| `dark_curator_spawn_calls` | 8 | 0 | **100% eliminated** |
| `bm25_900docs_short_ms` / `long_3000w_ms` | 90.16 / 614.39 ms | 95.34 / 631.91 ms | Preserved baseline (100% IEEE-754 bit-identical; reverted slower variant) |

### Structural Changes
- `store/sqlite_store.py`: Added `idx_chunks_seq (seq DESC)` and `idx_chunks_expires (expires_at)`, `PRAGMA user_version = 2` schema fast-path, `PRAGMA synchronous = NORMAL`, and column-projected streaming `live_chunks_for_onload(pool_chars)` (skips 8 KB `embedding` blobs and Pydantic validation, stops once `ONLOAD_POOL_CHARS` is reached).
- `hooks/user_prompt_submit.py`: Short-circuits curator IPC / `.curator.json` / `spawn_detached` when `CURATOR_ONLOAD_ENABLED` is `False`; fetches curator keys via O(k) `store.retrieve(k)` and uses `store.live_chunks_for_onload(ONLOAD_POOL_CHARS)` on the stickiness path.
- `curator/runtime.py`: Replaced Windows `tasklist.exe` subprocess in `pid_alive()` with 64-bit-safe `ctypes.WinDLL("kernel32", use_last_error=True)` `OpenProcess` + `GetExitCodeProcess` (`STILL_ACTIVE == 259`), eliminating substring false-positive PID matches and subprocess overhead.
- `hooks/_io.py`: Moved `SqliteStore` / `NullEmbedder` / `resolve_db_path` imports inside `open_store()` so `PreToolUse` (`needs_store=False`) never imports `pydantic` or `sqlite3`.

---

## 2. Security, Containment & Privacy Hardening
- **Tenant scope (`store/sqlite_store.py`, `store/memory.py`, `hooks/_io.py`, `curator/server.py`, `curator/client.py`, `curator/reconcile.py`):**
  - Enforced `allowed_prefix` on `store()` (`PermissionError` out-of-scope), `evict()` (`False`, no existence oracle), and `pin()` (`False`, no existence oracle).
  - Propagated `CC_ALLOWED_PREFIX` into `hooks/_io.open_store()`, `curator/server.run()`, `.curator.json` (verified by `client.request_onload()`), and `reconcile.py` (`migrate_wrong_dim_once` & `reconcile_once`).
  - Escaped SQL `LIKE` wildcards (`\`, `%`, `_`) with `ESCAPE '\'` plus Python boundary re-checks across `query`, `all_live_chunks`, `live_chunks_for_onload`, `list`, and `reconcile`.
- **PreToolUse guardrails (`guard/paths.py`, `guard/config.py`, `guard/secrets.py`, `hooks/pre_tool_use.py`, `hooks/hooks.json`):**
  - Fixed relative sensitive-dir matching (`.aws/credentials`, `.ssh/id_rsa`, `secrets/token`) via anchored globs and `os.path.realpath` symlink resolution (both raw and resolved paths checked).
  - Hardened Bash write-target parsing with `shlex` (`whitespace_split=True`, newline/subshell separators, wrapper flag skipping for `sudo`/`env`, quoted redirects, `tee`, `cp`/`mv` incl. `~/.ssh`/`.aws`, `sed -i`) and added `NotebookEdit` to `hooks/hooks.json` and `pre_tool_use.py`.
  - Made `.claude/cc-guard.json` / `$CC_GUARD_CONFIG` strictly union-only onto `DEFAULT_SENSITIVE_GLOBS` and `DEFAULT_SECRET_PATTERNS`, compile-validating extra regexes and falling back safely to defaults on malformed JSON.
- **Curator IPC & runtime (`curator/server.py`, `curator/client.py`, `curator/runtime.py`):**
  - Added mutual domain-separated HMAC authentication (`client_proof` + server `proof`, `hmac.compare_digest`), 64 KiB `MAX_LINE_BYTES` bounded `readline` on both server and client, malformed JSON type guards, and `NamedTemporaryFile` (`0o600`, `O_CREAT|O_EXCL|O_NOFOLLOW` on POSIX) + Windows `PermissionError` retry in `write_runtime`.
- **Path containment & privacy hygiene (`hooks/subagent_stop.py`, `store/paths.py`, `hooks/post_tool_use.py`, `capture/tool_result.py`, `observe/decision_log.py`):**
  - `subagent_stop.py`: rejects `..` traversal, sensitive paths/symlinks, parent-escaping symlinks, and files > 2 MiB; caps and redacts secrets before persisting summaries.
  - `store/paths.py`: verifies resolved `$CLAUDE_PROJECT_DIR/.context-curator/store.db` stays inside `CLAUDE_PROJECT_DIR` (blocks symlink escapes).
  - `post_tool_use.py`: redacts matched secret patterns before persisting `tool_response`.
  - `capture/tool_result.py`: records `provenance=session_id or "unknown-session"`.
  - `observe/decision_log.py`: caps sanitized session ID filenames at 64 chars (SHA-256 suffix on truncation) and redacts secrets before truncating `prompt_preview` to 80 chars.

---

## 3. Atlas v2 Shadow Forms, Sabotage Fixtures & Docs
- Adopted Atlas v2 (`docs/atlas/atlas.json` with 11 modules / 0 unmapped; `.github/workflows/atlas.yml` with `astral-sh/setup-uv@v5` + `uv sync --all-groups`; cross-platform `scripts/run_pytest_gate.mjs`).
- Authored 3 shadow Forms (all inferred entries marked `<!-- UNVERIFIED -->`) + 3 decision records (`docs/atlas/decisions/0001..0003-*.md`):
  1. `docs/atlas/forms/tenant-scope.md` (`tenant-scope.G1`, shadow)
  2. `docs/atlas/forms/pretool-guard-and-hooks.md` (`pretool-guard-and-hooks.G1`, shadow)
  3. `docs/atlas/forms/ranking-and-bm25-identity.md` (`ranking-and-bm25-identity.G1`, shadow)
- Automated sabotage fixtures in `tests/test_atlas_sabotage.py` run the exact `check` command strings from `docs/atlas/gates.json` on sabotaged copies and verify every gate exits non-zero (3/3 passed).
- Added `docs/SECURITY.md` (37 lines, <80), `docs/STATUS.md` (<3 KB, <=6 KB), and `.agents/skills/verify-context-curator/SKILL.md`.

---

## 4. Fresh-Context Adversarial Review Fixes Applied
A fresh-context adversarial `research` subagent reviewed `5ad834f..0d6d968` and surfaced 2 P0 and 7 P1 findings—all fixed and regression-tested:
1. **P0:** Bash `shlex` parser split Windows drive paths (`C:/...`), ignored `\n` multiline boundaries, and skipped subshells `(...)` -> switched to `whitespace_split=True`, `punctuation_chars="();<>|&\n"`, `whitespace=" \t\r"`, added `( ) { }` separators.
2. **P0:** Atlas `gates.json` `-k` filters skipped `test_tenant_isolation.py` and secret-scan tests, and `live_chunks_for_onload` lacked a scoped test -> removed narrow `-k` filters and added scoped `live_chunks_for_onload` + `reconcile` tests to `tests/test_tenant_isolation.py`.
3. **P1:** `cp`/`mv` to `~/.ssh` / `~/.aws` and `sudo -u root` / `env -u FOO` bypassed Bash target extraction -> fixed wrapper flag-value skipping and unconditional `dest/<src_basename>` check.
4. **P1:** Invalid regex in `.claude/cc-guard.json` aborted secret redaction -> compile-validate extra patterns in `load_config()` and catch `re.error` per pattern in `secrets.py`.
5. **P1:** `SubagentStop` persisted up to 2 MiB unredacted -> added `CAPTURE_MAX_CONTENT` cap + `redact_secrets`.
6. **P1:** `prompt[:80]` sliced secrets straddling offset 80 before redaction -> pass `prompt[:1024]`, redact first, then slice to 80 chars.
7. **P1:** Singleton `.curator.json` ignored `CC_ALLOWED_PREFIX` and `reconcile.py` touched all tenants -> stamped/verified `allowed_prefix` in `.curator.json` and scoped `reconcile.py` queries.
8. **P1:** POSIX `write_runtime` used predictable `.tmp` without `O_EXCL|O_NOFOLLOW` -> switched to `tempfile.NamedTemporaryFile` + Windows `PermissionError` retry on `os.replace`.
9. **P1:** Malformed JSON types in curator banner/response escaped `CuratorUnavailable` -> added strict type checks in `runtime.py` and `client.py`.

---

## 5. Verification & Residual Risks
- **Ruff:** `All checks passed!` (0 errors)
- **Atlas v2:** `map` (11 modules, 0 unmapped), `lint` (`lint: ok`), `check formchange --base 5ad834f` (`formchange: ok`), `gates run --where ci` (3/3 pass, 0 `could-not-run`), `parity` (`E-level: E0  ratio: 0.67`, exit 0), sabotage fixtures (`tests/test_atlas_sabotage.py`: 3/3 passed).
- **Pytest:** All unit, contract, BM25 bit-identity, hardening, sabotage, and integration tests pass except pre-existing hardware-ceiling test `tests/test_hooks_onload_smoke.py::test_onload_latency_ceiling_long_prompt` (which already failed on base `5ad834f` at 529ms under Windows sandbox CPU throttling; `test_onload_latency_ceiling_oversized_store` flipped from FAIL 543ms on `5ad834f` to PASS after our projected streaming optimization).
- **Residual risks / follow-ups:**
  - Confirm `<!-- UNVERIFIED -->` entries in the 3 shadow Forms with owner before promoting gates from `shadow` to `block` (requires >= 10 clean shadow runs).
  - Run `pwsh -NoProfile -File scripts/verify-plugin.ps1` outside sandbox if verifying installed plugin shims.
  - **Morning sweep:** Run Codex Stage-1 cross-family review (`worker_review`), push `feat/w7-hardening`, and open PR.
