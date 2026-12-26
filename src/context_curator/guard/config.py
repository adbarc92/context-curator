"""Guard configuration (design §3.3). Extra globs/patterns extend defaults via $CC_GUARD_CONFIG
or repo-local `.claude/cc-guard.json` (union-only: defaults can never be emptied/weakened)."""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

CAPTURE_TTL_S = 86_400      # live-capture chunk TTL
GUARD_MAX_SCAN = 262_144    # bytes; cap on secret-scan input (bounds regex cost)

DEFAULT_SENSITIVE_GLOBS = [
    # Precise patterns only. Blanket `*prod*`/`*secrets*` were dropped — they over-match
    # benign files (`product.py`, `production_notes.md`); blocking legitimate writes is the
    # failure mode that makes users disable a guardrail. A file literally named `secrets-prod`
    # (no dir/extension signal) is accepted residual surface.
    "**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/id_rsa*",
    "**/.aws/**", "**/.ssh/**", "**/secrets/**", "**/*.prod.*", "**/*.secret",
]
_GENERIC_SECRET_PAT = (
    r"(?i)(?:api[_-]?key|secret|token|password)(?:\\?['\"])?"
    r"\s*[:=]\s*\\?['\"][A-Za-z0-9_\-./+=]{16,}\\?['\"]"
)
_AWS_SECRET_PAT = (
    r"(?i)aws_secret_access_key(?:\\?['\"])?\s*[:=]\s*"
    r"\\?['\"][A-Za-z0-9/+=]{20,}\\?['\"]"
)
DEFAULT_SECRET_PATTERNS = [
    ("aws-access-key-id", r"AKIA[0-9A-Z]{16}"),
    ("private-key-block", r"-----BEGIN (?:[A-Z0-9-]+ )?PRIVATE KEY-----"),
    ("aws-secret-quoted", _AWS_SECRET_PAT),
    ("generic-secret",    _GENERIC_SECRET_PAT),
]


@dataclass
class GuardConfig:
    sensitive_globs: list[str]
    secret_patterns: list[tuple[str, str]]


def load_config() -> GuardConfig:
    globs = list(DEFAULT_SENSITIVE_GLOBS)
    patterns = list(DEFAULT_SECRET_PATTERNS)
    path = os.environ.get("CC_GUARD_CONFIG")
    candidate = Path(path) if path else Path(".claude/cc-guard.json")
    if candidate.exists():
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except Exception as e:
            print(
                f"[context-curator] invalid guard config {candidate}: {e}; using defaults",
                file=sys.stderr,
            )
            return GuardConfig(sensitive_globs=globs, secret_patterns=patterns)
        if not isinstance(data, dict):
            print(
                f"[context-curator] guard config {candidate} must be a JSON object; using defaults",
                file=sys.stderr,
            )
            return GuardConfig(sensitive_globs=globs, secret_patterns=patterns)
        extra_globs = data.get("sensitive_globs")
        if isinstance(extra_globs, list):
            seen_g = set(globs)
            for g in extra_globs:
                if isinstance(g, str) and g and g not in seen_g:
                    globs.append(g)
                    seen_g.add(g)
        extra_patterns = data.get("secret_patterns")
        if isinstance(extra_patterns, list):
            seen_p = set(patterns)
            for p in extra_patterns:
                if (
                    isinstance(p, (list, tuple))
                    and len(p) == 2
                    and isinstance(p[0], str)
                    and isinstance(p[1], str)
                ):
                    pair = (p[0], p[1])
                    if pair not in seen_p:
                        try:
                            re.compile(p[1])
                        except re.error as e:
                            print(
                                f"[context-curator] ignoring invalid regex {p[0]!r} in "
                                f"{candidate}: {e}",
                                file=sys.stderr,
                            )
                            continue
                        patterns.append(pair)
                        seen_p.add(pair)
    return GuardConfig(sensitive_globs=globs, secret_patterns=patterns)
