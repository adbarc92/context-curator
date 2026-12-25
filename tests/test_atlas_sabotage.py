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


def test_sabotage_tenant_scope_gate(tmp_path):
    repo = _stage_copy(tmp_path)
    target = repo / "src" / "context_curator" / "store" / "sqlite_store.py"
    src = target.read_text(encoding="utf-8")
    needle = (
        "        if not is_within_scope(key, self._allowed_prefix):\n"
        "            raise PermissionError("
    )
    assert needle in src, "sabotage anchor missing in sqlite_store.py"
    # Sabotage: disable write-scope enforcement in SqliteStore.store()
    target.write_text(
        src.replace(needle, "        if False:\n            raise PermissionError(", 1),
        encoding="utf-8",
    )
    r = _run_gate_cmd(_gate_check("tenant-scope.G1"), repo)
    assert r.returncode != 0, (
        f"tenant-scope.G1 MUST fail on write-scope sabotage!\n"
        f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
    )


def test_sabotage_pretool_guard_gate(tmp_path):
    repo = _stage_copy(tmp_path)
    target = repo / "src" / "context_curator" / "guard" / "paths.py"
    src = target.read_text(encoding="utf-8")
    needle = 'real = os.path.realpath(expanded).replace("\\\\", "/")'
    assert needle in src, "sabotage anchor missing in guard/paths.py"
    # Sabotage: disable symlink realpath resolution so symlink->.env bypasses the guard
    target.write_text(src.replace(needle, "real = norm", 1), encoding="utf-8")
    r = _run_gate_cmd(_gate_check("pretool-guard-and-hooks.G1"), repo)
    assert r.returncode != 0, (
        f"pretool-guard-and-hooks.G1 MUST fail on symlink-realpath sabotage!\n"
        f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
    )


def test_sabotage_ranking_bm25_gate(tmp_path):
    repo = _stage_copy(tmp_path)
    target = repo / "src" / "context_curator" / "bm25.py"
    src = target.read_text(encoding="utf-8")
    needle = "        out[key] = s"
    assert needle in src, "sabotage anchor missing in bm25.py"
    # Sabotage: perturb BM25 score by 1e-12 to break IEEE-754 bit-identity
    target.write_text(src.replace(needle, "        out[key] = s + 1e-12", 1), encoding="utf-8")
    r = _run_gate_cmd(_gate_check("ranking-and-bm25-identity.G1"), repo)
    assert r.returncode != 0, (
        f"ranking-and-bm25-identity.G1 MUST fail on BM25 bit-identity sabotage!\n"
        f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
    )
