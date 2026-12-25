"""PreToolUse guardrail hook (design §3.3-3.4). Blocks sensitive-path writes and secret
inputs (exit 2); never opens the store; fails open with a distinct marker on crash."""
from __future__ import annotations

import os
import re
import shlex

from context_curator.guard.config import load_config
from context_curator.guard.paths import is_sensitive_path
from context_curator.guard.secrets import scan_secrets
from context_curator.hooks._io import ALERT, HookResult, log, run_hook

_REDIRECT_FALLBACK = re.compile(
    r"""(?:>>|>\||>|<>|\btee\b(?:\s+-\S+)*)\s*(?:"([^"]+)"|'([^']+)'|([^\s;|&<>'"]+))"""
)
_REDIR_OPS = {">", ">>", ">|", "<>", "&>", "&>>"}
_SEP_OPS = {"|", "||", "&&", ";", "&", "\n", "(", ")", "{", "}"}
_WRAPPER_VALUE_FLAGS: dict[str, set[str]] = {
    "sudo": {"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-T", "-U"},
    "env": {"-u", "-C", "-S"},
    "command": set(),
    "builtin": set(),
}
_GUARDED = {"Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"}


def _segment_write_targets(seg: list[str]) -> list[str]:
    """Extract file write targets from a single parsed shell command segment."""
    targets: list[str] = []
    # 1) Redirections anywhere in the segment (e.g. `> ".env"`, `>> .ssh/authorized_keys`)
    cleaned: list[str] = []
    i = 0
    while i < len(seg):
        tok = seg[i]
        if tok in _REDIR_OPS:
            if i + 1 < len(seg) and seg[i + 1] not in _SEP_OPS and not seg[i + 1].startswith("&"):
                targets.append(seg[i + 1])
                i += 2
                continue
        elif tok in {"<", "<<", "<<<"}:
            i += 2
            continue
        cleaned.append(tok)
        i += 1

    # Skip leading env assignments (`FOO=bar`) and wrapper commands (`sudo -u root`, `env -u X`)
    idx = 0
    while idx < len(cleaned):
        t = cleaned[idx]
        if "=" in t and not t.startswith("-") and not t.startswith("/"):
            idx += 1
            continue
        if t in _WRAPPER_VALUE_FLAGS:
            val_flags = _WRAPPER_VALUE_FLAGS[t]
            idx += 1
            while idx < len(cleaned) and cleaned[idx].startswith("-"):
                flag = cleaned[idx]
                idx += 1
                if flag == "--":
                    break
                if flag in val_flags and idx < len(cleaned):
                    idx += 1
            continue
        break
    if idx >= len(cleaned):
        return targets

    cmd = os.path.basename(cleaned[idx])
    args = cleaned[idx + 1:]

    if cmd == "tee":
        after_dd = False
        for a in args:
            if not after_dd and a == "--":
                after_dd = True
                continue
            if not after_dd and a.startswith("-") and a != "-":
                continue
            if a and a != "-":
                targets.append(a)
    elif cmd in {"cp", "mv"}:
        target_dir: str | None = None
        operands: list[str] = []
        after_dd = False
        j = 0
        while j < len(args):
            a = args[j]
            if not after_dd and a == "--":
                after_dd = True
            elif not after_dd and a in {"-t", "--target-directory"} and j + 1 < len(args):
                target_dir = args[j + 1]
                j += 1
            elif not after_dd and a.startswith("--target-directory="):
                target_dir = a.split("=", 1)[1]
            elif not after_dd and a in {"-S", "--suffix"} and j + 1 < len(args):
                j += 1
            elif not after_dd and a.startswith("-"):
                pass
            else:
                operands.append(a)
            j += 1
        if target_dir:
            td_base = target_dir.rstrip("/\\")
            targets.append(target_dir)
            for op in operands:
                targets.append(f"{td_base}/{os.path.basename(op)}")
        elif len(operands) >= 2:
            dest = operands[-1]
            targets.append(dest)
            # Always also check dest/<src_basename> so `cp key ~/.ssh` or `mv a .aws` is caught
            # even when the destination directory does not yet exist or lacks a trailing slash.
            dest_base = dest.rstrip("/\\")
            for op in operands[:-1]:
                targets.append(f"{dest_base}/{os.path.basename(op)}")
    elif cmd == "sed":
        in_place = False
        has_expr_flag = False
        positionals: list[str] = []
        after_dd = False
        j = 0
        while j < len(args):
            a = args[j]
            if not after_dd and a == "--":
                after_dd = True
            elif not after_dd and (a == "--in-place" or a.startswith("--in-place=")):
                in_place = True
            elif not after_dd and a.startswith("-i"):
                in_place = True
                # BSD/macOS `sed -i '' 's/a/b/' file`: consume empty backup suffix if present
                if a == "-i" and j + 1 < len(args) and args[j + 1] == "":
                    j += 1
            elif not after_dd and a in {"-e", "-f", "--expression", "--file"}:
                has_expr_flag = True
                j += 1
            elif not after_dd and (
                a.startswith("--expression=") or a.startswith("--file=")
                or a.startswith("-e") or a.startswith("-f")
            ):
                has_expr_flag = True
            elif not after_dd and a.startswith("-"):
                if "i" in a[1:] and not a.startswith("--"):
                    in_place = True
            else:
                positionals.append(a)
            j += 1
        if in_place:
            files = positionals if has_expr_flag else positionals[1:]
            targets.extend(f for f in files if f)
    return targets


def _extract_bash_write_targets(cmd: str) -> list[str]:
    """Extract potential file-write targets from a Bash command (redirects, tee, cp/mv, sed -i)."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars="();<>|&\n")
        lex.whitespace = " \t\r"
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        # Unmatched quotes: fall back to quote-stripping regex for redirects/tee
        return [
            next(g for g in m.groups() if g is not None)
            for m in _REDIRECT_FALLBACK.finditer(cmd)
        ]

    targets: list[str] = []
    seg: list[str] = []
    for tok in tokens:
        if tok in _SEP_OPS:
            if seg:
                targets.extend(_segment_write_targets(seg))
                seg = []
        else:
            seg.append(tok)
    if seg:
        targets.extend(_segment_write_targets(seg))
    return targets


def _paths_and_texts(tool_name: str, ti: dict) -> tuple[list[str], list[str]]:
    """(sensitive-path candidates, secret-scan texts) per the §3.3 table."""
    if tool_name == "Write":
        return ([ti.get("file_path", "")], [ti.get("content", "")])
    if tool_name == "Edit":
        return ([ti.get("file_path", "")], [ti.get("new_string", "")])
    if tool_name == "MultiEdit":
        texts = [e.get("new_string", "") for e in ti.get("edits", []) if isinstance(e, dict)]
        return ([ti.get("file_path", "")], texts)
    if tool_name == "NotebookEdit":
        path = ti.get("notebook_path") or ti.get("file_path") or ""
        return ([path], [ti.get("new_source", "")])
    if tool_name == "Bash":
        cmd = ti.get("command") or ""
        return (_extract_bash_write_targets(cmd), [cmd])
    return ([], [])


def handle(event: dict) -> HookResult:
    tool_name = event.get("tool_name", "")
    ti = event.get("tool_input") or {}
    if tool_name not in _GUARDED:
        log(f"{ALERT} unhandled tool {tool_name!r}, allowing")
        return HookResult(0)
    cfg = load_config()
    paths, texts = _paths_and_texts(tool_name, ti)
    for p in paths:
        try:
            if p and is_sensitive_path(p, cfg.sensitive_globs):
                return HookResult(2, f"blocked: sensitive path '{p}'")
        except Exception as e:
            log(f"{ALERT} path check errored (allowing this check): {e}")
    for t in texts:
        try:
            hit = scan_secrets(t, cfg.secret_patterns)
            if hit:
                return HookResult(2, f"blocked: secret pattern '{hit}' in tool input")
        except Exception as e:
            log(f"{ALERT} secret scan errored (allowing this check): {e}")
    return HookResult(0)


def main() -> None:
    run_hook(handle, needs_store=False)


if __name__ == "__main__":
    main()
