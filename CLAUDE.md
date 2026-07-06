# ContextCurator — project instructions

<!-- BEGIN: ACTIVE-SESSION-PICKUP — remove this block when feat/learned-ranker-feasibility merges to main -->
## Active session pickup

Read [`docs/STATUS.md`](docs/STATUS.md) before doing anything else — it is the canonical living status. In short:

- **M0–M7 shipped; the semantic-relevance thesis is dead** (bge loses to BM25, powered). Two PRs pend merge — **#15 then #16** (order matters: #16's doc links resolve once #15 lands).
- **Live lead, RESOLVED this session:** the refetch-**stickiness** signal (once shelved as "circular") is the best cheap re-onload ranker (~0.45 nDCG, ~4× BM25) and robust under a temporal-gap sweep → it's the new **Track-A** ship target (stickiness-dominant, **not** a BM25 blend, which tested worse). Evidence + method: [`docs/superpowers/stickiness-probe-prereg.md`](docs/superpowers/stickiness-probe-prereg.md).
- **Next:** decide the a/b/c in STATUS.md §Next-steps 1, then merge / wire Track A. Gotcha: always `uv run --no-sync` (locked `cc-mcp.exe`).

If the branch has changed (e.g. PR #16 merged to `main`), this block and the pickup framing in STATUS.md are stale — skip them and delete this block.
<!-- END: ACTIVE-SESSION-PICKUP -->

## Library documentation
When working with any external library, framework, SDK, or CLI tool (the `mcp`
Python SDK, pydantic, pytest, etc.), use the **Context7** MCP (`resolve-library-id`
then `get-library-docs`) to fetch current docs before relying on memory. Context7
receives only library names + topics — never project code (DESIGN.md §9 privacy boundary).

## Stack
Python + UV. Run everything via `uv run`. SQLite-backed store; no external daemon.
