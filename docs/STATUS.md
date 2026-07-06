# ContextCurator — Status

> Canonical living status. **State summary** is rewritten in place each session; **Session log** is
> appended newest-first. Supersedes dated `Session-Pickup-*.md` snapshots (frozen history).

## State summary

**TL;DR:** M0–M7 shipped. The semantic-relevance thesis (the original "differentiator") is **dead** —
powered evals show bge loses to BM25. The salvage dig this session **resolved a live lead**: the
refetch-**stickiness** signal Cycle-1 had shelved as "circular" is actually the best cheap re-onload
ranker (~0.45 nDCG@10, ~4× BM25) and **robust** under a temporal-gap sweep → it's real, deployable,
and now the recommended Track-A ship target.

**Readiness:** No in-session code work outstanding. Repo is at a decision checkpoint.

**Open PRs (merge in this order — #16's doc links resolve once #15 lands):**
- [PR #15](https://github.com/adbarc92/context-curator/pull/15) `chore/post-m7-followups` — M7 close-out + M4d verdict + decision doc. **Merge first.**
- [PR #16](https://github.com/adbarc92/context-curator/pull/16) `feat/learned-ranker-feasibility` — learned-ranker Cycle-1 feasibility (GO). **Merge second.** *(This branch also now carries this session's docs-only salvage artifacts — see Session log; the Cycle-1 code is unchanged.)*

**Known gaps / caveats:**
- Stickiness verdict is **n=5 (feasibility strength)**; the tautology worry is de-risked but the
  *final powered* verdict is still gated on the ≥~45-session harvest. Absolute nDCG ~0.45 is modest
  because pools are needle-in-haystack (~460 candidates / ~2 gold) — that's the task, not the ranker.
- [#14](https://github.com/adbarc92/context-curator/issues/14) stays open on the residual Windows
  console-flash sub-item; [#12](https://github.com/adbarc92/context-curator/issues/12) is the upstream bug.

**Next steps:**
1. **Decide the a/b/c I left open:** (a) split this session's salvage docs onto a separate follow-up
   branch to keep #16 pristine, (b) draft the Track-A stickiness-ranker implementation plan, or
   (c) leave as-is. *(Default taken this session: committed docs on #16's branch; reversible via a
   cherry-pick if you want #16 pristine.)*
2. **Merge #15 then #16** (via PR; never push `main`). Delete stale `feat/m7-plugin-package` after.
3. **Track A (revised):** wire a **stickiness-dominant** ranker into
   [`onload/select.py`](../src/context_curator/onload/select.py) + `hooks/user_prompt_submit.py`
   (sort by past-refetch count of the file entity; BM25 tie-breaker only — **not** a 50/50 blend, which
   tested worse). Respect the p50<300ms / p95<600ms hook budget.
4. **Track B Cycle 2:** harvest ≥~45 sessions for the final powered learned-ranker verdict; keep
   refetch/locality **out** of the learned model (folding them in didn't help — `learned_plus` ≈ `learned_cheap`).

## What to pick up next
Start at Next-step 1 (the a/b/c decision) or jump straight to Track A. The full salvage evidence +
pre-registered method + outcome table live in
[`docs/superpowers/stickiness-probe-prereg.md`](superpowers/stickiness-probe-prereg.md). Local memory
`refetch-stickiness-salvage-lead` (surfaced automatically at SessionStart) carries the one-paragraph version.

## Servers / commands
- Always `uv run --no-sync` (the installed `cc-mcp.exe` is locked; plain `uv run` collides, `os error 32`).
- Reproduce the salvage numbers: scratchpad `salvage_probe.py` (solo/plus LOSO) and `stickiness_gap.py`
  (gap sweep), run with `uv run --no-sync --group learn python <path>`. Deterministic, seed 0. Real
  corpus in `src/context_curator/eval/fixtures/_real_local/` is gitignored; gold is CWD-dependent.

---

## Session log

### 2026-07-05 — salvage dig: stickiness is the real cheap ranker

- **Audited state:** two green PRs (#15→#16) pending merge; no in-session code work outstanding.
- **Wrote the LinkedIn "bitter-lesson" post** ([`docs/linkedin-bitter-lesson.md`](linkedin-bitter-lesson.md)).
- **Salvage investigation → RESOLVED.** Re-ran the two "circular" features
  (`prior_refetch_count`, `same_dir_recent`) as solo, parameter-free LOSO rankers: `prior_refetch`
  solo = **0.445** (~4.4× BM25's 0.102, > learned model's 0.306). Folding them into the logistic
  (`learned_plus` 0.299) did **not** beat the cheap model (0.306) — the raw count wins.
- **Pre-registered + ran a temporal-gap sweep** ([`docs/superpowers/stickiness-probe-prereg.md`](superpowers/stickiness-probe-prereg.md)):
  discovered the Cycle-1 windows were **already disjoint** (feature past-only, gold `[i,i+w]`), so 0.445
  was never a leak. Pushing the gold window up to 5 turns ahead: refetch nDCG **holds/rises**
  (0.445→0.459) while BM25 **decays** (0.102→0.080); lift vs BM25 excludes 0 at every gap and widens
  (+0.343→+0.377). A tautology would have collapsed → **stickiness is a robust, deployable prior.**
- **Product correction:** the rank-sum BM25 blend (0.36–0.38) is **worse** than pure stickiness → ship
  stickiness-dominant, BM25 as tie-breaker only.
- **State delta:** Track-A ship target upgraded from plain BM25 to a stickiness-dominant ranker. No code
  changed; artifacts are docs + a local memory. Session-state timeline save failed (`repo-key collision`)
  — captured via this doc + memory instead.
