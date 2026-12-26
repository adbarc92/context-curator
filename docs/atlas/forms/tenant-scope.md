---
form: tenant-scope
owner: alex
status: active
globs: ["src/context_curator/store/**", "src/context_curator/keys.py", "src/context_curator/mcp_server.py"]
level: E1
last-drill: never
---

## Purpose
Server-side tenant keyspace containment across SQLite, in-memory store, MCP facade, hooks, and curator.

## Interface
See map modules `store` and `core`.
Entry points: `Store` (`store/interface.py`), `is_within_scope` (`keys.py`), `build_default_store` (`mcp_server.py`).

## Invariants
I1: Every read method (`retrieve`, `query`, `all_live_chunks`, `live_chunks_for_onload`, `list`) never returns a key outside `allowed_prefix`, matched on `:` segment boundaries (`proj:t1` never matches `proj:t10`). <!-- UNVERIFIED -->
I2: `store()` outside `allowed_prefix` raises `PermissionError`, and out-of-scope `evict()`/`pin()` return `False` without mutating or leaking existence of rows. <!-- UNVERIFIED -->
I3: Every SQL `LIKE` prefix query in `SqliteStore` escapes `\`, `%`, and `_` with `ESCAPE '\'` and re-checks boundary scope in Python. <!-- UNVERIFIED -->

## Hidden decisions
- Out-of-scope `evict()` and `pin()` return `False` instead of raising so callers cannot probe whether a key exists in another tenant's namespace. <!-- UNVERIFIED -->
- `hooks/_io.open_store()` and `curator/server.run()` both read `CC_ALLOWED_PREFIX` so hooks and the background curator cannot bypass the MCP server's tenant fence. <!-- UNVERIFIED -->

## Hazards
- Dropping `ESCAPE '\'` or the `:` boundary check lets prefixes containing `_`/`%` or numeric prefixes (`t1` vs `t10`) leak cross-tenant rows while unit tests with alphanumeric prefixes still pass. <!-- UNVERIFIED -->
- `SqliteStore.live_chunks_for_onload()` streams a projected cursor; forgetting the `allowed_prefix` SQL predicate and Python re-check there silently bypasses tenant isolation on the hot onload path. <!-- UNVERIFIED -->

## Gates
| ID | Guards | Mode |
|----|--------|------|
| tenant-scope.G1 | I1, I2, I3 | shadow |

## Unenforced
None.

## Decisions
- [0001 Tenant scope Form](../decisions/0001-tenant-scope-form.md)
