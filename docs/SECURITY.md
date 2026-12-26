# Security & Threat Model — context-curator

Owner: Alex Barclay · Updated: 2026-12-25

## Trust boundaries
- **Repo workspace vs. operator shell:** Hooks execute with the local user's credentials; untrusted repos may contain adversarial `.claude/cc-guard.json`, symlinks, or tool output.
- **Tenant keyspace boundary:** `CC_ALLOWED_PREFIX` separates tenants sharing one SQLite database across `cc-mcp`, hooks, and the background curator.
- **Local IPC boundary:** The background curator binds `127.0.0.1:0` with a per-instance 256-bit token stored in `.curator.json` (`0o600` on POSIX).
- **Local store vs. external docs:** Project context stays strictly in local SQLite (`.context-curator/store.db`); no hook makes outbound network calls.

## Assets
- Sensitive local files (`.env*`, `.aws/**`, `.ssh/**`, `secrets/**`, `*.pem`, `*.key`, `*.prod.*`).
- Secrets appearing in tool inputs, tool responses, or user prompts.
- Per-tenant chunks in `.context-curator/store.db` and per-session logs in `.context-curator/decisions/`.
- Curator IPC session token in `.curator.json`.

## In-scope threats
- Cross-tenant read/write/evict/pin or SQL `LIKE` wildcard leakage -> server-side `is_within_scope` on all operations + `ESCAPE '\'` -> `tenant-scope.G1` (`tests/test_tenant_isolation.py`, `tests/test_store_contract.py`).
- Sensitive-path write bypass via relative dirs, symlinks, Bash quoting/`tee`/`cp`/`mv`/`sed -i`, `NotebookEdit`, or malicious `.claude/cc-guard.json` -> `realpath` + anchored glob check, `shlex` write-target parser, union-only guard config -> `pretool-guard-and-hooks.G1` (`tests/test_guard.py`, `tests/test_hooks_guard.py`, `tests/test_w7_hardening.py`).
- Secret persistence in `store.db` or `decisions/*.jsonl` -> `redact_secrets` before capture and decision logging -> `tests/test_w7_hardening.py`.
- Unauthenticated local loopback IPC or line-flood OOM on curator -> mutual domain-separated HMAC handshake (`client_proof` + server `proof`) + 64 KiB `readline` bound -> `tests/test_curator_server_dispatch.py`, `tests/test_w7_hardening.py`.
- Symlink / traversal escape in `SubagentStop` transcript reads or `$CLAUDE_PROJECT_DIR/.context-curator` -> containment + 2 MiB transcript cap -> `tests/test_w7_hardening.py`.

## Non-goals
- Kernel/OS isolation against another process running as the same OS user with direct filesystem access to `.context-curator/store.db`.
- Hard-blocking every shell obfuscation (e.g., `base64 | sh`, arbitrary Python one-liners); `PreToolUse` is a fail-open defense-in-depth guardrail, not a sandbox.
- Live context-window eviction (unsupported by Claude Code CLI; `cc_evict` removes from SQLite only).

## Accepted risks
- Fail-open hook exit 0 on unexpected exception (Owner: Alex, avoids bricking an interactive Claude session; emits greppable `[context-curator GUARD-FAILOPEN]` to stderr).
- Secret scan window capped at 256 KiB (`GUARD_MAX_SCAN`) and capture truncated at 32 KiB (`CAPTURE_MAX_CONTENT`) (Owner: Alex, bounds regex latency on hot hook path).
- Windows ACLs on `.curator.json` rely on user-profile / project directory ACLs rather than POSIX `0o600` (Owner: Alex, loopback-only + dark by default).

## Security seams & Atlas Forms
- [tenant-scope](atlas/forms/tenant-scope.md) (`tenant-scope.G1`)
- [pretool-guard-and-hooks](atlas/forms/pretool-guard-and-hooks.md) (`pretool-guard-and-hooks.G1`)
- [ranking-and-bm25-identity](atlas/forms/ranking-and-bm25-identity.md) (`ranking-and-bm25-identity.G1`)
