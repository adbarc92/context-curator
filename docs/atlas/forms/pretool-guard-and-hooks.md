---
form: pretool-guard-and-hooks
owner: alex
status: active
globs: ["src/context_curator/guard/**", "src/context_curator/hooks/**"]
level: E1
last-drill: never
---

## Purpose
PreToolUse sensitive-path and secret guardrails plus the fail-open stdout/exit contract shared by all five Claude Code hooks.

## Interface
See map modules `guard` and `hooks`.
Entry points: `pre_tool_use.handle`, `is_sensitive_path`, `load_config`, and `hooks._io.run_hook`.

## Invariants
I1: `is_sensitive_path` evaluates both the normalized raw path (anchored for relative directories like `.aws/credentials` and `secrets/token`) and `os.path.realpath` so symlinks to sensitive targets and broken sensitive-named symlinks are both blocked. <!-- UNVERIFIED -->
I2: `load_config` strictly unions repo-local `.claude/cc-guard.json` globs and secret patterns onto `DEFAULT_SENSITIVE_GLOBS` and `DEFAULT_SECRET_PATTERNS`, and malformed JSON falls back to defaults with a stderr warning. <!-- UNVERIFIED -->
I3: Hook stdout emits exact `hookSpecificOutput` JSON with no trailing newline only when `exit_code == 0` and `additional_context` is set; exit 2 blocks emit zero stdout bytes. <!-- UNVERIFIED -->

## Hidden decisions
- Repo-local `.claude/cc-guard.json` is union-only because a malicious repository could otherwise ship `{"sensitive_globs": [], "secret_patterns": []}` to silently disable PreToolUse guardrails. <!-- UNVERIFIED -->
- `hooks/_io.py` keeps `SqliteStore` and `NullEmbedder` imports lazy inside `open_store()` so `PreToolUse` (`needs_store=False`) never pays Pydantic or SQLite import latency. <!-- UNVERIFIED -->

## Hazards
- Switching `json.dump(obj, sys.stdout)` in `_emit_inject` to `print(json.dumps(obj))` adds a trailing newline that silently breaks Claude Code's `additionalContext` JSON parse. <!-- UNVERIFIED -->
- Replacing `shlex`-based Bash write-target parsing with a naive whitespace regex misses quoted redirects (`> ".env"`), `tee -a`, `cp`/`mv`, and `sed -i`. <!-- UNVERIFIED -->

## Gates
| ID | Guards | Mode |
|----|--------|------|
| pretool-guard-and-hooks.G1 | I1, I2, I3 | shadow |

## Unenforced
None.

## Decisions
- [0002 PreToolUse guard and hooks Form](../decisions/0002-pretool-guard-and-hooks-form.md)
