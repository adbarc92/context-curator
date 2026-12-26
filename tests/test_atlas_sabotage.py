"""Atlas v2 sabotage fixtures: prove every gate in docs/atlas/gates.json exits non-zero
on a deliberate violation of its guarded invariant.

Each test copies the repo's source/tests/scripts into a temp directory, injects a minimal
violation of one invariant, and executes the EXACT `check` command string from
`docs/atlas/gates.json` against the sabotaged copy.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATES_JSON = ROOT / "docs" / "atlas" / "gates.json"


def _gate_check(gate_id: str) -> str:
    data = json.loads(GATES_JSON.read_text(encoding="utf-8"))
    for g in data["gates"]:
        if g["id"] == gate_id:
            return g["check"]
    raise KeyError(f"gate {gate_id!r} not found in {GATES_JSON}")


def _stage_copy(tmp_path: Path) -> Path:
    dest = tmp_path / "repo"
    dest.mkdir()
    for rel in ("src", "tests", "scripts", "hooks"):
        shutil.copytree(
            ROOT / rel,
            dest / rel,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "_real_local"),
        )
    shutil.copy2(ROOT / "pyproject.toml", dest / "pyproject.toml")
    return dest


def _run_gate_cmd(cmd: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "ATLAS_PYTHON": sys.executable}
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        shell=True,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _assert_sabotage_caught(gate_id: str, repo: Path, mutate) -> None:
    cmd = _gate_check(gate_id)
    clean = _run_gate_cmd(cmd, repo)
    assert clean.returncode == 0, (
        f"{gate_id} clean baseline MUST pass before sabotage!\n"
        f"STDOUT:\n{clean.stdout}\nSTDERR:\n{clean.stderr}"
    )
    mutate()
    r = _run_gate_cmd(cmd, repo)
    assert r.returncode == 1 and "FAILED" in r.stdout, (
        f"{gate_id} MUST fail with a pytest assertion failure (exit 1 + FAILED) on sabotage, "
        f"got exit {r.returncode}!\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
    )


def test_sabotage_tenant_scope_gate(tmp_path):
    repo = _stage_copy(tmp_path)
    target = repo / "src" / "context_curator" / "store" / "sqlite_store.py"
    src = target.read_text(encoding="utf-8")
    needle = (
        "        if not is_within_scope(key, self._allowed_prefix):\n"
        "            raise PermissionError("
    )
    assert needle in src, "sabotage anchor missing in sqlite_store.py"
    _assert_sabotage_caught(
        "tenant-scope.G1",
        repo,
        lambda: target.write_text(
            src.replace(needle, "        if False:\n            raise PermissionError(", 1),
            encoding="utf-8",
        ),
    )


def test_sabotage_pretool_guard_gate(tmp_path):
    repo = _stage_copy(tmp_path)
    target = repo / "src" / "context_curator" / "guard" / "paths.py"
    src = target.read_text(encoding="utf-8")
    needle = 'real = os.path.realpath(expanded).replace("\\\\", "/")'
    assert needle in src, "sabotage anchor missing in guard/paths.py"
    _assert_sabotage_caught(
        "pretool-guard-and-hooks.G1",
        repo,
        lambda: target.write_text(src.replace(needle, "real = norm", 1), encoding="utf-8"),
    )


def test_sabotage_ranking_bm25_gate(tmp_path):
    repo = _stage_copy(tmp_path)
    target = repo / "src" / "context_curator" / "bm25.py"
    src = target.read_text(encoding="utf-8")
    needle = "        out[key] = s"
    assert needle in src, "sabotage anchor missing in bm25.py"
    _assert_sabotage_caught(
        "ranking-and-bm25-identity.G1",
        repo,
        lambda: target.write_text(
            src.replace(needle, "        out[key] = s + 1e-12", 1), encoding="utf-8"
        ),
    )
