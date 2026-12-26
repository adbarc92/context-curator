"""Frozen Red-to-Green adversarial security, concurrency, and hook hardening tests (Surge AB6)."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from context_curator.capture.tool_result import CAPTURE_MAX_CONTENT
from context_curator.curator import client, config, reconcile, runtime
from context_curator.embeddings import Embedder, NullEmbedder
from context_curator.guard.config import DEFAULT_SECRET_PATTERNS
from context_curator.guard.paths import is_sensitive_path
from context_curator.guard.secrets import redact_secrets, scan_secrets
from context_curator.hooks import _io, post_tool_use, pre_tool_use, subagent_stop
from context_curator.observe import decision_log as dl
from context_curator.store.sqlite_store import SqliteStore


@pytest.mark.parametrize(
    "cmd",
    [
        "echo hi\n\ncp a .env",
        "echo hi &&\ncp a .env",
        "echo hi;\ncp a .env",
        "(echo x)>.env",
        "echo a;>.env",
        "true&&>.env",
        "(echo a)|tee .env",
        "(true);cp a .env",
        "echo x >& .env",
    ],
)
def test_P0_1_pretool_bash_compound_punctuation_blocked(cmd: str) -> None:
    res = pre_tool_use.handle({"tool_name": "Bash", "tool_input": {"command": cmd}})
    assert res.exit_code == 2, f"Expected exit 2 for {cmd!r}, got {res}"


def test_P0_2_json_secrets_and_posttool_dict_redacted(tmp_path: Path) -> None:
    for payload in [
        '{"api_key": "super_secret_api_key_123456"}',
        '{"password": "my_production_password_9876"}',
        '{"secret": "abcdefgh1234567890"}',
    ]:
        assert scan_secrets(payload, DEFAULT_SECRET_PATTERNS) is not None, f"missed {payload}"
        red = redact_secrets(payload, DEFAULT_SECRET_PATTERNS)
        assert "super_secret_api_key_123456" not in red
        assert "my_production_password_9876" not in red
        assert "abcdefgh1234567890" not in red

    store = SqliteStore(str(tmp_path / "s.db"), NullEmbedder())
    try:
        post_tool_use.handle(
            {
                "tool_name": "Bash",
                "session_id": "s1",
                "tool_use_id": "tu1",
                "tool_response": {"stdout": 'token="super_secret_token_9999"'},
            },
            store,
        )
        chunks = store.all_live_chunks()
        assert len(chunks) == 1
        assert "super_secret_token_9999" not in chunks[0].content
    finally:
        store.close()


def test_P0_3_sqlite_store_multithreaded_writes_zero_loss(tmp_path: Path) -> None:
    store = SqliteStore(str(tmp_path / "mt.db"), NullEmbedder())
    errors: list[Exception] = []

    def worker(tid: int) -> None:
        try:
            for i in range(40):
                store.store(f"k:{tid}:{i}", f"payload {tid} {i}")
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    try:
        assert not errors, f"multi-threaded writes raised: {errors[:3]}"
        assert len(store.all_live_chunks()) == 160
    finally:
        store.close()


def test_P1_1_reconcile_once_no_stale_embedding_overwrite(tmp_path: Path) -> None:
    store = SqliteStore(str(tmp_path / "rec.db"), NullEmbedder())
    try:
        store.store("k1", "old text")

        class RacingEmbedder:
            dim = 3

            def embed(self, text: str) -> list[float]:
                store.store("k1", "new text")
                return [1.0, 0.0, 0.0]

        reconcile.reconcile_once(store, RacingEmbedder(), batch=10)
        chunk = store.retrieve("k1")
        assert chunk is not None
        assert chunk.content == "new text"
        assert chunk.embedding is None, "stale embedding overwrote newer content!"
    finally:
        store.close()


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        '{"state":"warming","pid":"bad"}',
        '{"state":"warming","pid":1,"started_at":123}',
        '{"state":"warming","pid":null}',
    ],
)
def test_P1_2_malformed_curator_runtime_triggers_respawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    db = tmp_path / "store.db"
    rt = config.runtime_path(str(db))
    rt.write_text(raw, encoding="utf-8")
    monkeypatch.setenv("CC_DB_PATH", str(db))
    with pytest.raises(client.CuratorUnavailable) as exc:
        client.request_onload("hello", k=5, token_budget=500)
    assert exc.value.respawn is True


def test_P1_3_migrate_wrong_dim_handles_corrupt_embedding_json(tmp_path: Path) -> None:
    store = SqliteStore(str(tmp_path / "corrupt.db"), NullEmbedder())
    try:
        store.store("k1", "alpha")
        store._conn.execute("UPDATE chunks SET embedding='not-json' WHERE key='k1'")
        store.store("k2", "beta")
        store._conn.execute("UPDATE chunks SET embedding='123' WHERE key='k2'")
        fixed = reconcile.migrate_wrong_dim_once(store, dim=3)
        assert fixed == 2
        assert store.retrieve("k1").embedding is None
        assert store.retrieve("k2").embedding is None
    finally:
        store.close()


def test_P1_4_subagent_stop_boundary_secret_and_malformed_jsonl(tmp_path: Path) -> None:
    from context_curator.capture.tool_result import CAPTURE_MAX_CONTENT

    tp = tmp_path / "transcript.jsonl"
    boundary_text = ("a" * (CAPTURE_MAX_CONTENT - 10)) + "AKIAIOSFODNN7EXAMPLE"
    tp.write_text(
        "[]\n"
        '{"type":"assistant","message":"not-a-dict"}\n'
        '{"type":"assistant","message":{"content":[123,{"type":"text","text":'
        + json.dumps(boundary_text)
        + "}]}}\n",
        encoding="utf-8",
    )
    store = SqliteStore(str(tmp_path / "sub.db"), NullEmbedder())
    try:
        subagent_stop.handle({"session_id": "sub1", "transcript_path": str(tp)}, store)
        chunks = store.all_live_chunks()
        assert len(chunks) == 1
        assert "AKIAIOSFOD" not in chunks[0].content, "boundary-straddling secret leaked!"
    finally:
        store.close()


def test_P1_5_and_P1_6_non_dict_stdin_and_decision_log_redaction_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # P1-5: non-dict JSON on stdin returns {}
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))
    assert _io.read_event() == {}

    # Non-str content / null edits in PreToolUse do not crash
    res = pre_tool_use.handle(
        {"tool_name": "Write", "tool_input": {"file_path": ".env", "content": None}}
    )
    assert res.exit_code == 2
    res2 = pre_tool_use.handle(
        {"tool_name": "MultiEdit", "tool_input": {"file_path": "ok.py", "edits": None}}
    )
    assert res2.exit_code == 0

    # P1-6: decision_log falls back to DEFAULT_SECRET_PATTERNS if load_config raises
    db = tmp_path / "dl.db"
    monkeypatch.setenv("CC_DB_PATH", str(db))
    monkeypatch.setattr(dl, "load_config", lambda: (_ for _ in ()).throw(OSError("boom")))
    dl.record_decision("s1", "AKIAIOSFODNN7EXAMPLE please", "stickiness", ["k1"])
    recs = dl.read_recent("s1", 5)
    assert len(recs) == 1
    assert "AKIAIOSFODNN7EXAMPLE" not in recs[0].prompt_preview
    assert dl._tail_lines(dl.decision_log_path("s1"), 0) == []

    # P2-3: trailing spaces/dots on sensitive path
    assert is_sensitive_path(".env ", ["**/.env"]) is True
    assert is_sensitive_path("server.pem.", ["**/*.pem"]) is True


def test_perf_stickiness_onload_matches_stickiness_select_exactly(tmp_path: Path) -> None:
    import random

    from context_curator.entities import entity_tags
    from context_curator.onload.select import (
        ONLOAD_K,
        ONLOAD_POOL_CHARS,
        ONLOAD_TOKEN_BUDGET,
        stickiness_select,
    )

    rng = random.Random(7)
    words = [f"tok{i}" for i in range(60)]
    paths = [f"/repo/p{i}.py" for i in range(10)]
    store = SqliteStore(str(tmp_path / "eq.db"), NullEmbedder())
    try:
        for i in range(80):
            body = " ".join(rng.choice(words) for _ in range(rng.randint(15, 80)))
            tags = ["read", *entity_tags({rng.choice(paths)})] if rng.random() < 0.65 else ["bash"]
            store.store(f"session:s:tool:t{i}", body, tags=tags)
        store.store("proj:x:conventions", "durable conventions", pin=False)
        store.store("pinned:1", "pinned content", pin=True)

        for prompt in ["tok1 tok5 tok9", "", " ".join(rng.choice(words) for _ in range(250))]:
            ref = stickiness_select(
                prompt,
                store.live_chunks_for_onload(ONLOAD_POOL_CHARS),
                k=ONLOAD_K,
                token_budget=ONLOAD_TOKEN_BUDGET,
            )
            fast = store.stickiness_onload(
                prompt,
                k=ONLOAD_K,
                token_budget=ONLOAD_TOKEN_BUDGET,
                pool_chars=ONLOAD_POOL_CHARS,
            )
            assert [c.key for c in fast] == [c.key for c in ref]
    finally:
        store.close()


def test_m3_schema_v3_to_v4_migration_preserves_rows_and_indexes(tmp_path: Path) -> None:
    """P0-1 regression: opening an existing v3 DB without dl/content_len must migrate cleanly."""
    import sqlite3

    db = tmp_path / "v3.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE chunks (
            key TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            tags TEXT NOT NULL,
            source TEXT NOT NULL,
            created_at TEXT NOT NULL,
            last_onloaded_at TEXT,
            pin INTEGER NOT NULL,
            ttl_s INTEGER,
            provenance TEXT,
            embedding TEXT,
            expires_at TEXT,
            seq INTEGER NOT NULL
        );
        CREATE TABLE cc_meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO chunks
            (key, content, tags, source, created_at, pin, seq)
        VALUES
            ('session:s:tool:old1', 'legacy auth token handler', '["read"]',
             'tool:Read', '2099-01-01T00:00:00+00:00', 0, 1);
        PRAGMA user_version = 3;
        """
    )
    conn.close()

    store = SqliteStore(str(db), NullEmbedder())
    try:
        assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 4
        out = store.stickiness_onload("legacy auth", k=5, token_budget=2000, pool_chars=100_000)
        assert [c.key for c in out] == ["session:s:tool:old1"]
        # Ensure evict deletes cleanly and leaves no stale row.
        assert store.evict("session:s:tool:old1") is True
        assert store.retrieve("session:s:tool:old1") is None
    finally:
        store.close()


@pytest.mark.parametrize(
    "cmd",
    [
        ">&2 cp foo.txt .env",
        "2>&1 cp foo.txt .env",
        "cp foo.txt .aws/credentials >&2",
        "cp foo.txt .aws/credentials 2>&1",
        "cp foo.txt .aws/credentials 2>/dev/null",
        "mv foo.txt secrets/token 2>&1",
        'echo "unclosed; echo x >& .env',
    ],
)
def test_m3_pre_tool_use_blocks_fd_dup_and_fallback_bypasses(cmd: str) -> None:
    res = pre_tool_use.handle({"tool_name": "Bash", "tool_input": {"command": cmd}})
    assert res.exit_code == 2, f"Expected exit 2 for {cmd!r}, got {res.exit_code}"


def test_m3_post_tool_use_redacts_json_secrets_inside_dict_and_keeps_truncated_marker(
    tmp_path: Path,
) -> None:
    store = SqliteStore(str(tmp_path / "post.db"), NullEmbedder())
    try:
        secret = "super_secret_api_key_123456"
        post_tool_use.handle(
            {
                "tool_name": "Bash",
                "session_id": "s1",
                "tool_use_id": "u_json",
                "tool_input": {"command": "curl ..."},
                "tool_response": {"stdout": f'{{"api_key": "{secret}"}}', "stderr": ""},
            },
            store,
        )
        chunk = store.retrieve("session:s1:tool:u_json")
        assert chunk is not None
        assert secret not in chunk.content
        assert "[REDACTED:generic-secret]" in chunk.content

        # Long payload whose redaction shrinks length below CAPTURE_MAX_CONTENT keeps marker.
        long_secret = "A" * 400
        payload = (f'api_key="{long_secret}" ' * 90)  # > 36 KiB raw, shrinks < 32 KiB after redact
        assert len(payload) > CAPTURE_MAX_CONTENT
        post_tool_use.handle(
            {
                "tool_name": "Bash",
                "session_id": "s1",
                "tool_use_id": "u_trunc",
                "tool_input": {},
                "tool_response": payload,
            },
            store,
        )
        c2 = store.retrieve("session:s1:tool:u_trunc")
        assert c2 is not None
        assert long_secret not in c2.content
        assert c2.content.endswith("\n…[truncated]")
    finally:
        store.close()


def test_m3_reconcile_evict_restore_seq_reuse_does_not_stamp_stale_vector(
    tmp_path: Path,
) -> None:
    class _RewriteOnEmbed(Embedder):
        def __init__(self, store: SqliteStore) -> None:
            self._store = store

        @property
        def dim(self) -> int:
            return 2

        def embed(self, text: str) -> list[float]:
            # Evict + re-store reuses MAX(seq) = 1 with different content!
            self._store.evict("k1")
            self._store.store("k1", "brand new content")
            return [1.0, 0.0]

    store = SqliteStore(str(tmp_path / "rec_reuse.db"), NullEmbedder())
    try:
        store.store("k1", "original content")
        updated = reconcile.reconcile_once(store, _RewriteOnEmbed(store), batch=4)
        assert updated == 0
        c = store.retrieve("k1")
        assert c is not None
        assert c.content == "brand new content"
        assert c.embedding is None
    finally:
        store.close()


def test_m3_discover_handles_non_string_started_at(tmp_path: Path) -> None:
    rt = tmp_path / "rt.json"
    rt.write_text('{"state":"warming","pid":1234,"started_at":999}', encoding="utf-8")
    disc = runtime.discover(
        rt, age_s=lambda s: float(len(s)), deadlines={"warming": 60}, alive=lambda _: True
    )
    assert disc.respawn is True
