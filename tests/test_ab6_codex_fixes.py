"""Regression tests for the Codex Stage-1 P1 findings on surge-ab6-v2."""
from __future__ import annotations

import io
import json

import pytest

from context_curator.capture.subagent import capture_subagent_summary
from context_curator.capture.tool_result import capture_tool_result
from context_curator.curator.reconcile import reconcile_once
from context_curator.embeddings import HashingEmbedder, NullEmbedder
from context_curator.hooks import _io as hooks_io
from context_curator.hooks import post_tool_use
from context_curator.store.memory import InMemoryStore
from context_curator.store.sqlite_store import SqliteStore

SCOPE = "proj:acme:tenant:t1"


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "cc.db")
    monkeypatch.setenv("CC_DB_PATH", path)
    monkeypatch.delenv("CC_ALLOWED_PREFIX", raising=False)
    return path


# --- P1-1: captured chunks are namespaced under the tenant scope ------------

def test_capture_tool_result_persists_under_configured_scope(db, monkeypatch):
    monkeypatch.setenv("CC_ALLOWED_PREFIX", SCOPE)
    store = hooks_io.open_store()
    try:
        key = capture_tool_result(
            store, session_id="s1", tool_name="Read", content="hello", call_id="c1"
        )
        assert key == f"{SCOPE}:session:s1:tool:c1"
    finally:
        store.close()

    reopened = hooks_io.open_store()
    try:
        chunk = reopened.retrieve(key)
        assert chunk is not None
        assert chunk.content == "hello"
        assert chunk.provenance == "s1"
        assert [c.key for c in reopened.all_live_chunks()] == [key]
    finally:
        reopened.close()

    other = SqliteStore(
        db_path=db, embedder=NullEmbedder(), allowed_prefix="proj:acme:tenant:t2"
    )
    try:
        assert other.retrieve(key) is None
        assert other.all_live_chunks() == []
    finally:
        other.close()


def test_post_tool_use_hook_captures_write_result_and_ledger_under_scope(
    db, monkeypatch, capsys
):
    # run_hook() swallows PermissionError, so assert on persisted rows, not only the exit code.
    # A Write also exercises the ledger, which runs BEFORE the tool-result capture.
    monkeypatch.setenv("CC_ALLOWED_PREFIX", SCOPE)
    event = {
        "tool_name": "Write",
        "session_id": "s1",
        "tool_input": {"file_path": "src/a.py", "content": "x = 1"},
        "tool_response": "wrote src/a.py",
        "tool_use_id": "u1",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    with pytest.raises(SystemExit) as exc:
        post_tool_use.main()
    assert exc.value.code == 0
    assert "capture failed" not in capsys.readouterr().err

    store = hooks_io.open_store()
    try:
        assert store.retrieve(f"{SCOPE}:session:s1:tool:u1").content == "wrote src/a.py"
        assert store.retrieve(f"{SCOPE}:shared:file_ledger:src/a.py") is not None
    finally:
        store.close()


def test_subagent_summary_is_captured_under_scope():
    store = InMemoryStore(embedder=NullEmbedder(), allowed_prefix=SCOPE)
    key = capture_subagent_summary(store, subagent_id="sub1", summary="found it")
    assert key == f"{SCOPE}:shared:exploration:sub1"
    assert store.retrieve(key).content == "found it"


@pytest.mark.parametrize("env_value", [None, ""])
def test_capture_key_format_unchanged_without_scope(db, monkeypatch, env_value):
    if env_value is not None:
        monkeypatch.setenv("CC_ALLOWED_PREFIX", env_value)
    store = hooks_io.open_store()
    try:
        key = capture_tool_result(
            store, session_id="s1", tool_name="Read", content="hello", call_id="c1"
        )
        assert key == "session:s1:tool:c1"
        assert store.retrieve(key) is not None
    finally:
        store.close()


# --- P1-2: case-only prefix collisions cannot starve scoped reconciliation --

def _embedded_keys(db_path: str) -> set[str]:
    store = SqliteStore(db_path=db_path, embedder=NullEmbedder())
    try:
        return {c.key for c in store.all_live_chunks() if c.embedding is not None}
    finally:
        store.close()


def _seed(db_path: str, keys: list[str]) -> None:
    store = SqliteStore(db_path=db_path, embedder=NullEmbedder())
    try:
        for key in keys:
            store.store(key, f"content of {key}")
    finally:
        store.close()


def test_reconcile_not_starved_by_case_only_prefix_collision(db):
    batch = 4
    mine = {"proj:a:doc0", "proj:a:doc1"}
    _seed(db, [f"proj:A:doc{i}" for i in range(batch * 3)] + sorted(mine))

    embedder = HashingEmbedder(dim=16)
    scoped = SqliteStore(db_path=db, embedder=embedder, allowed_prefix="proj:a")
    try:
        assert reconcile_once(scoped, embedder, batch=batch) == len(mine)
        assert reconcile_once(scoped, embedder, batch=batch) == 0  # nothing left in scope
    finally:
        scoped.close()
    assert _embedded_keys(db) == mine


@pytest.mark.parametrize("prefix", ["proj:a_b", "proj:50%", "proj:x*[y]?", "proj:a\\b", "proj:é"])
def test_reconcile_scope_is_literal_and_segment_bounded(db, prefix):
    mine = {prefix, f"{prefix}:doc"}
    _seed(db, [f"{prefix}0:doc", f"{prefix}x", "proj:aXb:doc", "proj:500:doc", *sorted(mine)])

    embedder = HashingEmbedder(dim=16)
    scoped = SqliteStore(db_path=db, embedder=embedder, allowed_prefix=prefix)
    try:
        # batch == len(mine): any out-of-scope row reaching LIMIT would displace one of ours.
        assert reconcile_once(scoped, embedder, batch=len(mine)) == len(mine)
    finally:
        scoped.close()
    assert _embedded_keys(db) == mine
