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


def is_sensitive_path(path: str, globs: list[str]) -> bool:
    expanded = os.path.expanduser(path)
    norm = os.path.normpath(expanded).replace("\\", "/")
    if _matches_any(norm, globs):
        return True
    try:
        real = os.path.realpath(expanded).replace("\\", "/")
    except OSError:
        return False
    if real != norm and _matches_any(real, globs):
        return True
    return False
