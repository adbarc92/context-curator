---
form: ranking-and-bm25-identity
owner: alex
status: active
globs: ["src/context_curator/bm25.py", "src/context_curator/onload/**"]
level: E1
last-drill: never
---

## Purpose
Bit-identical BM25 tie-break scoring and refetch-stickiness onload ranking shared verbatim between live hooks and offline evaluation.

## Interface
See map modules `onload` and `core`.
Entry points: `bm25_scores` (`bm25.py`), `refetch_counts` / `stickiness_rank` (`onload/stickiness.py`), `stickiness_select` / `seed_select` (`onload/select.py`).

## Invariants
I1: `bm25_scores` returns IEEE-754 bit-identical floats to `_reference_bm25` across ASCII, Unicode, surrogate, and long-prompt inputs. <!-- UNVERIFIED -->
I2: `refetch_counts` matches both the pairwise entity-containment definition and `eval.learned.feasibility.prior_refetch_scores` on all path hierarchies. <!-- UNVERIFIED -->
I3: Durable chunks (`pin=True` or `proj:*:conventions`) are exclusively selected by `seed_select` and excluded from `stickiness_select`, `onload_select`, and `recency_select`. <!-- UNVERIFIED -->

## Hidden decisions
- `bm25_scores` adds per-term contributions in exact prompt position order (`sorted(i for term in tf for i in qpos[term])`) rather than arbitrary dict order because IEEE-754 float addition is non-associative and published keystone numbers require bit-identity. <!-- UNVERIFIED -->
- `stickiness_select` budgets against `rendered_body(c)` (1,200 chars) rather than raw `c.content` so large frequently-reread files are not rejected by first-fit budgeting. <!-- UNVERIFIED -->

## Hazards
- Reordering float additions or changing `df` counting in `bm25_scores` passes rank-order smoke tests while drifting published keystone eval metrics. <!-- UNVERIFIED -->
- Forking `stickiness_rank` or `bm25_scores` between `onload/` and `eval/` breaks the measured-equals-shipped guarantee. <!-- UNVERIFIED -->

## Gates
| ID | Guards | Mode |
|----|--------|------|
| ranking-and-bm25-identity.G1 | I1, I2, I3 | shadow |

## Unenforced
None.

## Decisions
- [0003 Ranking and BM25 identity Form](../decisions/0003-ranking-and-bm25-identity-form.md)
