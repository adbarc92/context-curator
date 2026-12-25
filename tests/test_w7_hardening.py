"""Wave 7 security, privacy, containment, and hot-path regression tests."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from context_curator.capture.tool_result import capture_tool_result
from context_curator.curator import client, runtime
from context_curator.embeddings import HashingEmbedder, NullEmbedder
from context_curator.guard.config import (
    DEFAULT_SECRET_PATTERNS,
    DEFAULT_SENSITIVE_GLOBS,
    load_config,
)
from context_curator.guard.paths import is_sensitive_path
from context_curator.hooks import _io as hooks_io
from context_curator.hooks import post_tool_use, pre_tool_use, subagent_stop
from context_curator.observe import decision_log as dl
from context_curator.store.memory import InMemoryStore
from context_curator.store.paths import resolve_db_path
from context_curator.store.sqlite_store import SqliteStore

# --- 1. Tenant scope across hooks & store -----------------------------------

def test_hooks_open_store_honors_cc_allowed_prefix(tmp_path, monkeypatch):
    db = tmp_path / "scoped.db"
    monkeypatch.setenv("CC_DB_PATH", str(db))
    monkeypatch.setenv("CC_ALLOWED_PREFIX", "proj:acme:tenant:t1")
    store = hooks_io.open_store()
    try:
        store.store("proj:acme:tenant:t1:doc", "ok")
        with pytest.raises(PermissionError):
            store.store("proj:acme:tenant:t2:doc", "forbidden")
    finally:
        store.close()


def test_sqlite_list_like_escape_backslash_percent_underscore(tmp_path):
    store = SqliteStore(db_path=str(tmp_path / "like.db"), embedder=NullEmbedder())
    try:
        store.store("proj:a_b:1", "v1")
        store.store("proj:aXb:1", "v2")
        store.store("proj:50%:1", "v3")
        store.store("proj:500:1", "v4")
        store.store("proj:a\\b:1", "v5")
        assert store.list("proj:a_b") == ["proj:a_b:1"]
        assert store.list("proj:50%") == ["proj:50%:1"]
        assert store.list("proj:a\\b") == ["proj:a\\b:1"]
    finally:
        store.close()


# --- 2. PreToolUse sensitive-path, symlink, bash, NotebookEdit, config ------

@pytest.mark.parametrize("path", [
    ".aws/credentials",
    ".ssh/id_rsa",
    "secrets/token",
    "./.aws/credentials",
    "sub/../.ssh/config",
    ".env",
    ".env.local",
])
def test_relative_sensitive_dir_paths_caught(path):
    assert is_sensitive_path(path, DEFAULT_SENSITIVE_GLOBS)


def test_symlink_target_caught_via_realpath(tmp_path, monkeypatch):
    real_env = tmp_path / ".env"
    real_env.write_text("SECRET=1", encoding="utf-8")
    link = tmp_path / "innocent.txt"
    try:
        os.symlink(real_env, link)
    except OSError:
        # Windows without developer mode / SeCreateSymbolicLinkPrivilege: simulate realpath
        monkeypatch.setattr(
            os.path,
            "realpath",
            lambda p: str(real_env) if str(p) == str(link) else str(p),
        )
    assert is_sensitive_path(str(link), DEFAULT_SENSITIVE_GLOBS)


def test_broken_symlink_named_sensitive_still_caught(tmp_path):
    assert is_sensitive_path(str(tmp_path / ".env"), DEFAULT_SENSITIVE_GLOBS)


@pytest.mark.parametrize("cmd", [
    'echo x > ".env"',
    "echo x >> '.aws/credentials'",
    "echo x > C:/Users/alice/.env",
    "echo x | tee -a .env",
    'echo x | tee -ai ".env" out.log',
    "cp foo.txt .env",
    'mv foo.txt ".aws/credentials"',
    "cp id_pub .ssh/",
    "cp id_pub ~/.ssh",
    "mv creds ~/.aws",
    "sudo -u root cp foo.txt .env",
    "env -u FOO tee .env",
    "set -e\ncp foo.txt .env",
    "# comment\ncp foo.txt .env",
    "(cp foo.txt .env)",
    "sed -i 's/a/b/' .env",
    'sed -i.bak "s/a/b/" ".env"',
    "sed -i '' 's/a/b/' .env",
    "sed -i -e 's/a/b/' .env",
])
def test_bash_write_targets_blocked(cmd):
    r = pre_tool_use.handle({"tool_name": "Bash", "tool_input": {"command": cmd}})
    assert r.exit_code == 2, f"expected block for command: {cmd}"


def test_notebook_edit_guarded_for_path_and_secret():
    r_path = pre_tool_use.handle({
        "tool_name": "NotebookEdit",
        "tool_input": {"notebook_path": "secrets/run.ipynb", "new_source": "x = 1"},
    })
    assert r_path.exit_code == 2

    r_sec = pre_tool_use.handle({
        "tool_name": "NotebookEdit",
        "tool_input": {
            "notebook_path": "analysis.ipynb",
            "new_source": "key = 'AKIAIOSFODNN7EXAMPLE'",
        },
    })
    assert r_sec.exit_code == 2

    r_ok = pre_tool_use.handle({
        "tool_name": "NotebookEdit",
        "tool_input": {"notebook_path": "analysis.ipynb", "new_source": "print(42)"},
    })
    assert r_ok.exit_code == 0


def test_guard_config_is_union_only_and_malformed_falls_back(tmp_path, monkeypatch, capsys):
    cfg_file = tmp_path / "cc-guard.json"
    cfg_file.write_text(
        json.dumps({"sensitive_globs": [], "secret_patterns": []}), encoding="utf-8"
    )
    monkeypatch.setenv("CC_GUARD_CONFIG", str(cfg_file))
    cfg = load_config()
    assert set(DEFAULT_SENSITIVE_GLOBS).issubset(set(cfg.sensitive_globs))
    assert set(DEFAULT_SECRET_PATTERNS).issubset(set(cfg.secret_patterns))

    # Extra entries are unioned in
    cfg_file.write_text(
        json.dumps({
            "sensitive_globs": ["**/custom.vault"],
            "secret_patterns": [["custom-tok", "CUST_[0-9]{8}"]],
        }),
        encoding="utf-8",
    )
    cfg2 = load_config()
    assert "**/custom.vault" in cfg2.sensitive_globs
    assert ("custom-tok", "CUST_[0-9]{8}") in cfg2.secret_patterns
    assert "**/.env" in cfg2.sensitive_globs

    # Malformed JSON falls back to defaults with warning (no crash)
    cfg_file.write_text("{not-json", encoding="utf-8")
    cfg3 = load_config()
    assert cfg3.sensitive_globs == DEFAULT_SENSITIVE_GLOBS
    assert cfg3.secret_patterns == DEFAULT_SECRET_PATTERNS
    assert "invalid guard config" in capsys.readouterr().err


# --- 3. Curator client bounded readline -------------------------------------

def test_curator_client_rejects_oversized_banner():
    token = runtime.new_token()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        try:
            conn, _ = srv.accept()
            f = conn.makefile("rwb")
            f.readline()
            f.write(b"a" * (client.MAX_LINE_BYTES + 128) + b"\n")
            f.flush()
            conn.close()
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()
    try:
        with pytest.raises(client.CuratorUnavailable):
            client.request_onload_at(
                "127.0.0.1", port, token, "p", k=10, token_budget=None, deadline_s=2.0
            )
    finally:
        srv.close()


# --- 4. Path containment & privacy hygiene ----------------------------------

def test_subagent_stop_rejects_traversal_sensitive_and_oversized(tmp_path, monkeypatch):
    good = tmp_path / "ok.jsonl"
    good.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}})
        + "\n",
        encoding="utf-8",
    )
    assert subagent_stop.extract_summary({"transcript_path": str(good)}) == "ok"

    # Traversal (`..`) rejected
    trav = str(tmp_path / "sub" / ".." / "ok.jsonl")
    assert subagent_stop.extract_summary({"transcript_path": trav}) == ""

    # Sensitive file rejected
    env_file = tmp_path / ".env"
    env_file.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "no"}]}})
        + "\n",
        encoding="utf-8",
    )
    assert subagent_stop.extract_summary({"transcript_path": str(env_file)}) == ""

    # Oversized file rejected
    monkeypatch.setattr(subagent_stop, "MAX_TRANSCRIPT_BYTES", 32)
    assert subagent_stop.extract_summary({"transcript_path": str(good)}) == ""


def test_resolve_db_path_rejects_symlink_escape(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    cc_dir = proj / ".context-curator"
    monkeypatch.delenv("CC_DB_PATH", raising=False)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    try:
        os.symlink(outside, cc_dir, target_is_directory=True)
    except OSError:
        # Simulate symlink escape if OS disallows unprivileged symlinks
        orig_resolve = Path.resolve

        def fake_resolve(self, strict=False):
            if self.name == "store.db":
                return outside / "store.db"
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(ValueError, match="escapes CLAUDE_PROJECT_DIR"):
        resolve_db_path()


def test_post_tool_use_redacts_secrets_before_storing():
    s = InMemoryStore(embedder=HashingEmbedder(dim=16))
    post_tool_use.handle(
        {
            "tool_name": "Bash",
            "session_id": "s1",
            "tool_input": {"command": "env"},
            "tool_response": "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE ok",
            "tool_use_id": "u1",
        },
        s,
    )
    chunk = s.retrieve("session:s1:tool:u1")
    assert chunk is not None
    assert "AKIAIOSFODNN7EXAMPLE" not in chunk.content
    assert "[REDACTED:aws-access-key-id]" in chunk.content


def test_capture_tool_result_sets_provenance():
    s = InMemoryStore(embedder=HashingEmbedder(dim=16))
    k1 = capture_tool_result(s, session_id="sess-42", tool_name="Read", content="hi", call_id="c1")
    k2 = capture_tool_result(s, session_id="", tool_name="Read", content="hi", call_id="c2")
    assert s.retrieve(k1).provenance == "sess-42"
    assert s.retrieve(k2).provenance == "unknown-session"


def test_decision_log_caps_session_id_and_redacts_prompt_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "decisions_dir", lambda: tmp_path / "decisions")
    long_a = "sess_" + ("a" * 200) + "_1"
    long_b = "sess_" + ("a" * 200) + "_2"
    pa = dl.decision_log_path(long_a)
    pb = dl.decision_log_path(long_b)
    assert len(pa.stem) <= len("decisions-") + 64
    assert pa != pb

    dl.record_decision("s1", "use key AKIAIOSFODNN7EXAMPLE now", "stickiness", ["k1"])
    rec = dl.read_recent("s1", 1)[0]
    assert "AKIAIOSFODNN7EXAMPLE" not in rec.prompt_preview
    assert "[REDACTED:aws-access-key-id]" in rec.prompt_preview


# --- 5. Perf invariants: projected onload parity + PreToolUse lazy import ---

def test_live_chunks_for_onload_matches_newest_pool_and_skips_embeddings(tmp_path):
    store = SqliteStore(db_path=str(tmp_path / "p.db"), embedder=HashingEmbedder(dim=32))
    try:
        store.store("session:x:tool:old", "o" * 50, tags=["read"])
        store.store("session:x:tool:dead", "d" * 50, ttl_s=0)
        store.store("pinned:1", "p" * 50, pin=True)
        store.store("proj:app:conventions", "c" * 50)
        store.store("session:x:tool:mid", "m" * 50, tags=["read"])
        store.store("session:x:tool:new", "n" * 50, tags=["read"])
        pool = store.live_chunks_for_onload(pool_chars=90)
        assert [c.key for c in pool] == ["session:x:tool:new", "session:x:tool:mid"]
        assert all(c.embedding is None for c in pool)
    finally:
        store.close()


def test_pre_tool_use_import_does_not_load_pydantic_or_sqlite3():
    code = (
        "import sys; import context_curator.hooks.pre_tool_use; "
        "assert 'pydantic' not in sys.modules, 'pydantic eagerly imported'; "
        "assert 'sqlite3' not in sys.modules, 'sqlite3 eagerly imported'; "
        "print('OK')"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert r.stdout.strip() == "OK"


# --- 6. Adversarial review P0/P1 regression tests ---------------------------

def test_invalid_regex_in_guard_config_is_skipped_not_fatal(tmp_path, monkeypatch, capsys):
    cfg_file = tmp_path / "bad-regex.json"
    cfg_file.write_text(
        json.dumps({"secret_patterns": [["broken", "["]]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CC_GUARD_CONFIG", str(cfg_file))
    cfg = load_config()
    assert all(name != "broken" for name, _ in cfg.secret_patterns)
    assert "ignoring invalid regex" in capsys.readouterr().err

    # Decision log redaction and PostToolUse still redact default secrets cleanly
    monkeypatch.setattr(dl, "decisions_dir", lambda: tmp_path / "decisions")
    dl.record_decision("s1", "key AKIAIOSFODNN7EXAMPLE", "stickiness", ["k1"])
    rec = dl.read_recent("s1", 1)[0]
    assert "AKIAIOSFODNN7EXAMPLE" not in rec.prompt_preview


def test_subagent_stop_redacts_secrets_and_truncates(tmp_path):
    tp = tmp_path / "sub.jsonl"
    summary_text = "found key AKIAIOSFODNN7EXAMPLE " + ("z" * 40_000)
    tp.write_text(
        json.dumps(
            {"type": "assistant", "message": {"content": [{"type": "text", "text": summary_text}]}}
        )
        + "\n",
        encoding="utf-8",
    )
    s = InMemoryStore(embedder=HashingEmbedder(dim=16))
    subagent_stop.handle({"transcript_path": str(tp), "session_id": "sub1"}, s)
    got = s.retrieve("shared:exploration:sub1")
    assert got is not None
    assert "AKIAIOSFODNN7EXAMPLE" not in got.content
    assert "[REDACTED:aws-access-key-id]" in got.content
    assert got.content.endswith("…[truncated]")


def test_decision_log_redacts_secret_straddling_80_char_boundary(tmp_path, monkeypatch):
    from context_curator.hooks import user_prompt_submit as ups

    monkeypatch.setattr(dl, "decisions_dir", lambda: tmp_path / "decisions")
    monkeypatch.setattr(ups.config, "CURATOR_ONLOAD_ENABLED", False)
    s = InMemoryStore(embedder=HashingEmbedder(dim=16))
    s.store("session:x:tool:a", "alpha")
    # Secret starts at char 70, straddling the 80-char preview boundary
    prompt = ("a" * 70) + "AKIAIOSFODNN7EXAMPLE trailing"
    ups.handle({"prompt": prompt, "session_id": "s-boundary"}, s)
    rec = dl.read_recent("s-boundary", 1)[0]
    assert "AKIAIOS" not in rec.prompt_preview
    assert len(rec.prompt_preview) <= 80


def test_curator_client_rejects_tenant_mismatch_and_malformed_json_types(tmp_path, monkeypatch):
    from context_curator.curator import config as curator_config

    db = str(tmp_path / "tenant.db")
    runtime.write_runtime(
        curator_config.runtime_path(db),
        {
            "state": "ready",
            "pid": os.getpid(),
            "port": 1,
            "token": "tok",
            "dim": 384,
            "started_at": "2026-12-25T00:00:00+00:00",
            "embedder": "hashing",
            "allowed_prefix": "proj:a",
        },
    )
    monkeypatch.setenv("CC_DB_PATH", db)
    monkeypatch.setenv("CC_ALLOWED_PREFIX", "proj:b")
    with pytest.raises(client.CuratorUnavailable) as exc:
        client.request_onload("p", k=10, token_budget=None)
    assert exc.value.respawn is False

    # Malformed non-dict banner or non-str proof raises CuratorUnavailable (not TypeError)
    assert runtime.verify_proof("tok", "nonce", 123) is False  # type: ignore[arg-type]
    assert runtime.verify_client_proof("tok", "nonce", None) is False  # type: ignore[arg-type]
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve_list():
        try:
            conn, _ = srv.accept()
            f = conn.makefile("rwb")
            f.readline()
            f.write(b"[]\n")
            f.flush()
            conn.close()
        except OSError:
            pass

    threading.Thread(target=serve_list, daemon=True).start()
    try:
        with pytest.raises(client.CuratorUnavailable):
            client.request_onload_at(
                "127.0.0.1", port, "tok", "p", k=10, token_budget=None, deadline_s=2.0
            )
    finally:
        srv.close()
