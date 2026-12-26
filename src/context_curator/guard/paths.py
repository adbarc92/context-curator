"""Sensitive-path matching (design §3.3). Normalizes ~ and .., resolves symlinks, and matches
both raw and resolved paths (anchored and basename) so relative dirs like `.aws/credentials` and
symlinks pointing to sensitive targets are always caught."""
from __future__ import annotations

import os
from fnmatch import fnmatch


def _matches_any(norm: str, globs: list[str]) -> bool:
    base = norm.rsplit("/", 1)[-1]
    anchored = norm if norm.startswith("/") else "/" + norm
    for g in globs:
        if (
            fnmatch(norm, g)
            or fnmatch(anchored, g)
            or fnmatch(base, g)
            or fnmatch(base, g.replace("**/", ""))
        ):
            return True
    return False


def _strip_win_trailing(norm: str) -> str:
    """Windows strips trailing spaces/dots on file open (`.env ` -> `.env`)."""
    parts = norm.split("/")
    cleaned = [p if p in ("", ".", "..") else p.rstrip(" .") for p in parts]
    return "/".join(cleaned)


def is_sensitive_path(path: str, globs: list[str]) -> bool:
    expanded = os.path.expanduser(path)
    norm = os.path.normpath(expanded).replace("\\", "/")
    if _matches_any(norm, globs):
        return True
    win_clean = _strip_win_trailing(norm)
    if win_clean != norm and _matches_any(win_clean, globs):
        return True
    try:
        real = os.path.realpath(expanded).replace("\\", "/")
    except OSError:
        return False
    if real != norm and _matches_any(real, globs):
        return True
    real_clean = _strip_win_trailing(real)
    if real_clean != real and _matches_any(real_clean, globs):
        return True
    return False
