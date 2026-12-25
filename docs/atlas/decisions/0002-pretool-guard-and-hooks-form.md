# 0002 PreToolUse guard and hooks Form

## Status
Proposed (shadow gate; pending owner confirmation of `<!-- UNVERIFIED -->` entries)

## Context
The five Claude Code hooks (`PreToolUse`, `PostToolUse`, `SubagentStop`, `SessionStart`, `UserPromptSubmit`) execute with the user's shell credentials and communicate via a strict stdout-only JSON contract on exit 0 and block via exit 2. Wave 7 fixed relative directory glob matching, symlink realpath checking, union-only guard config, Bash write-target parsing, and `NotebookEdit` coverage. Silent drift in any of these can bypass guardrails or break Claude Code's `additionalContext` JSON parsing.

## Decision
Adopt the `pretool-guard-and-hooks` Atlas Form covering `src/context_curator/guard/**` and `src/context_curator/hooks/**`, guarded by shadow gate `pretool-guard-and-hooks.G1` in `docs/atlas/gates.json`. Sabotage fixtures live in `tests/test_atlas_sabotage.py::test_sabotage_pretool_guard_gate`.

## Alternatives considered
- Document hook and guard contracts only in `DESIGN.md` / `docs/CODEBASE-DIGEST.md`: rejected because passive docs are not injected on file read or mechanically verified on change.
- Separate `guard` and `hooks` into two Forms: rejected to stay within the 3-Form adoption budget while keeping the shared guard/stdout contract cohesive.

## Consequences
- Edits to `guard/` or `hooks/` trigger the `pretool-guard-and-hooks` Form injection and shadow gate `pretool-guard-and-hooks.G1`.
- Normative edits to `docs/atlas/forms/pretool-guard-and-hooks.md` require a decision record in the same PR.
