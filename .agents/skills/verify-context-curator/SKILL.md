---
name: verify-context-curator
description: Run offline verification for context-curator (pytest, ruff, hot-path benchmark, Atlas v2 lint/gates/parity/sabotage, and optional Windows plugin smoke). Use before committing or opening PRs in context-curator.
---

# Verify `context-curator`

Offline, deterministic verification workflow for `context-curator`.

## 1. Environment setup (Windows sandbox-safe)
From the repo or worktree root:
```powershell
uv sync --offline --all-groups
```
> On Windows inside a sandbox, invoke `.venv\Scripts\python.exe -m pytest -p no:cacheprovider` and `.venv\Scripts\python.exe -m ruff check --no-cache .` directly rather than `uv run` (avoids `Failed to canonicalize script path`). Outside a sandbox or on Linux/macOS, `uv run --no-sync pytest -p no:cacheprovider` and `uv run ruff check .` work identically.

## 2. Unit, contract, hardening, and sabotage tests
```powershell
.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q
.venv\Scripts\python.exe -m ruff check --no-cache .
```
Pass bar:
- `ruff check` exits 0 with 0 errors.
- All non-latency-hardware-sensitive tests pass, including:
  - `tests/eval/test_bm25_equivalence.py` (BM25 IEEE-754 bit-identity)
  - `tests/test_tenant_isolation.py` and `tests/test_store_contract.py`
  - `tests/test_w7_hardening.py` (security, containment, privacy, lazy-import)
  - `tests/test_atlas_sabotage.py` (every Atlas gate fails on deliberate violation)

## 3. Hot-path benchmark
```powershell
.venv\Scripts\python.exe scripts\bench_hotpaths.py
```
Confirm:
- `dark_curator_spawn_calls == 0`
- `pid_alive_current_pid_ms < 5`
- `post_tool_use_200_writes_ms < 250`
- `ups_short_2000_chunks_384d_ms < 300`

## 4. Atlas v2 checks
```powershell
node .atlas/atlas.mjs map
node .atlas/atlas.mjs lint
node .atlas/atlas.mjs gates run --where ci --json > outcomes.json
node .atlas/atlas.mjs parity --outcomes outcomes.json
Remove-Item outcomes.json
```
Pass bar:
- `lint` prints `lint: ok` (0 issues).
- `outcomes.json` has 0 `could-not-run` and 0 `fail` entries.
- `parity` exits 0 with 0 failures and 0 warnings.
- After committing on a feature branch: `node .atlas/atlas.mjs check formchange --base <base-sha>` prints 0 violations.

## 5. Installed plugin smoke (Windows, outside sandbox only)
```powershell
pwsh -NoProfile -File scripts\verify-plugin.ps1
```
Pass bar: 4 `OK:` lines + `VERIFY PASS`, exit 0. Clean up any temporary `outcomes.json` before committing.
