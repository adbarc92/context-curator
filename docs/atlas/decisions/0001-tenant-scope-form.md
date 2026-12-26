# 0001 Tenant scope Form

## Status
Proposed (shadow gate; pending owner confirmation of `<!-- UNVERIFIED -->` entries)

## Context
ContextCurator enforces multi-tenant isolation server-side via `CC_ALLOWED_PREFIX` across `SqliteStore`, `InMemoryStore`, `mcp_server.py`, `hooks/_io.py`, and `curator/server.py`. Wave 7 closed write/evict/pin scope bypasses, added SQL `LIKE` wildcard escaping (`ESCAPE '\'`), and introduced a projected streaming query (`live_chunks_for_onload`). A silent regression in any of these paths would leak or corrupt cross-tenant chunks while ordinary single-tenant unit tests still pass.

## Decision
Adopt the `tenant-scope` Atlas Form covering `src/context_curator/store/**`, `src/context_curator/keys.py`, and `src/context_curator/mcp_server.py`, guarded by shadow gate `tenant-scope.G1` in `docs/atlas/gates.json`. Sabotage fixtures live in `tests/test_atlas_sabotage.py::test_sabotage_tenant_scope_gate`.

## Alternatives considered
- Rely on PR review and existing tests without a Form: rejected because new projected SQL queries (such as `live_chunks_for_onload`) or `LIKE` queries can easily omit `ESCAPE '\'` or scope checks.
- Start `tenant-scope.G1` in `block` mode immediately: rejected per Atlas v2 ground rules (new gates start in `shadow` mode until ledger evidence supports owner promotion).

## Consequences
- Every PR modifying store/key/MCP files receives the `tenant-scope` Form on read and runs `tenant-scope.G1` in shadow mode locally and in CI.
- Any future normative change to `docs/atlas/forms/tenant-scope.md` requires a new decision record.
