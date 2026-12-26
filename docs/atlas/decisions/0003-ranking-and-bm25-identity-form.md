# 0003 Ranking and BM25 identity Form

## Status
Proposed (shadow gate; pending owner confirmation of `<!-- UNVERIFIED -->` entries)

## Context
Track A ships refetch stickiness with a BM25 tie-break as the live onload ranker, sharing `bm25_scores` and `stickiness_rank` verbatim between live hooks and the offline eval harness (`measured == shipped`). Past keystone numbers depend on IEEE-754 bit-identity in `bm25_scores`, exact equivalence between `refetch_counts` and `prior_refetch_scores`, and strict separation between SessionStart durable chunks and per-prompt onload candidates.

## Decision
Adopt the `ranking-and-bm25-identity` Atlas Form covering `src/context_curator/bm25.py` and `src/context_curator/onload/**`, guarded by shadow gate `ranking-and-bm25-identity.G1` in `docs/atlas/gates.json`. Sabotage fixtures live in `tests/test_atlas_sabotage.py::test_sabotage_ranking_bm25_gate`.

## Alternatives considered
- Guard only `bm25.py` without `onload/`: rejected because `stickiness.py` and `select.py` hold the refetch-equivalence and durable-exclusion invariants that pair with BM25 on the live onload path.
- Relax BM25 checks from bit-identity to approximate float equality: rejected because published keystone verdicts require bit-reproducible scores.

## Consequences
- Any optimization or refactor touching `bm25.py` or `onload/` is checked against `ranking-and-bm25-identity.G1` in shadow mode locally and in CI.
- Normative edits to `docs/atlas/forms/ranking-and-bm25-identity.md` require a decision record in the same PR.
