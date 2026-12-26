"""Curator server: single-instance lock, warming->ready lifecycle, accept loop with idle
timeout INSIDE it, per-connection HMAC handshake, reconcile thread, teardown (design §5.1-5.3)."""
from __future__ import annotations

import json
import os
import socket
import threading
import traceback
from pathlib import Path

from context_curator.curator import config, reconcile, runtime
from context_curator.curator.handler import handle_onload
from context_curator.embeddings import Embedder, FastEmbedEmbedder, HashingEmbedder
from context_curator.models import utcnow_iso
from context_curator.store.sqlite_store import SqliteStore

MAX_LINE_BYTES = 65_536


def _readline_bounded(f, max_bytes: int = MAX_LINE_BYTES) -> bytes:
    line = f.readline(max_bytes + 1)
    if len(line) > max_bytes:
        raise ValueError("line exceeds maximum length")
    return line


def make_embedder() -> Embedder:
    return HashingEmbedder() if config.CURATOR_EMBEDDER == "hashing" else FastEmbedEmbedder()


def serve_connection(conn: socket.socket, token: str, read_store, embedder: Embedder) -> None:
    """One connection: mutual-auth hello -> proof -> {onload|ping}.
    Client proves token knowledge via HMAC over `nonce` (`client_proof`); server proves token
    knowledge via domain-separated HMAC (`proof`). Rejects unauthenticated or oversized lines."""
    f = None
    try:
        conn.settimeout(config.REQUEST_DEADLINE_S * 4)
        f = conn.makefile("rwb")
        first = _readline_bounded(f)
        if not first:
            return
        msg = json.loads(first)
        if not isinstance(msg, dict):
            return
        nonce = msg.get("nonce")
        if msg.get("op") != "hello" or not isinstance(nonce, str) or not nonce:
            f.write((json.dumps({"ok": False, "error": "handshake"}) + "\n").encode())
            f.flush()
            return
        if not runtime.verify_client_proof(token, nonce, msg.get("client_proof", "")):
            f.write((json.dumps({"ok": False, "error": "unauthorized"}) + "\n").encode())
            f.flush()
            return
        proof = runtime.make_proof(token, nonce)
        f.write((json.dumps({"server": "context-curator", "proof": proof}) + "\n").encode())
        f.flush()
        req_line = _readline_bounded(f)
        req = json.loads(req_line or "{}")
        if not isinstance(req, dict):
            resp = {"ok": False, "error": "invalid request"}
        else:
            op = req.get("op")
            if op == "ping":
                resp = {"ok": True}
            elif op == "onload":
                resp = handle_onload(read_store, embedder, req)
            else:
                resp = {"ok": False, "error": "unknown op"}
        f.write((json.dumps(resp) + "\n").encode())
        f.flush()
    except (OSError, ValueError):
        pass                                        # client bailed / malformed / oversized -> drop
    except Exception:                               # a handler bug must NOT kill the accept loop
        if config.CURATOR_DEBUG:
            traceback.print_exc()
    finally:
        if f is not None:
            try:
                f.close()
            except OSError:
                pass
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        try:
            conn.close()
        except OSError:
            pass


def run(db_path: str) -> int:
    parent = Path(db_path).parent
    if str(parent):
        parent.mkdir(parents=True, exist_ok=True)
    lock = runtime.try_lock(config.lock_path(db_path))
    if lock is None:
        return 0                                         # another curator owns this store
    rt = config.runtime_path(db_path)
    srv = None
    read_store = None
    write_store = None
    stop = threading.Event()
    rec = None
    try:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        port = srv.getsockname()[1]
        token = runtime.new_token()
        started = utcnow_iso()
        embedder = make_embedder()  # cheap: model load is lazy (.dim known now)
        allowed_prefix = os.environ.get("CC_ALLOWED_PREFIX") or None
        warming_state = "warming" if config.CURATOR_EMBEDDER == "hashing" else "provisioning"
        base = {"pid": os.getpid(), "port": port, "token": token,
                "dim": embedder.dim, "started_at": started, "embedder": config.CURATOR_EMBEDDER,
                "allowed_prefix": allowed_prefix}
        runtime.write_runtime(rt, {"state": warming_state, **base})  # discoverable BEFORE load
        try:
            embedder.embed("warmup")  # force model load now (download if needed)
        except Exception:
            if config.CURATOR_DEBUG:  # a persistent load failure must be visible
                traceback.print_exc()
            return 1
        read_store = SqliteStore(db_path=db_path, embedder=embedder, allowed_prefix=allowed_prefix)
        write_store = SqliteStore(db_path=db_path, embedder=embedder, allowed_prefix=allowed_prefix)
        reconcile.migrate_wrong_dim_once(write_store, dim=embedder.dim)
        runtime.write_runtime(rt, {"state": "ready", **base})
        rec = threading.Thread(target=reconcile.reconcile_loop,
                               args=(write_store, embedder),
                               kwargs=dict(batch=config.RECONCILE_BATCH,
                                           interval_s=config.RECONCILE_INTERVAL_S, stop=stop),
                               daemon=True)
        rec.start()
        srv.settimeout(config.IDLE_TIMEOUT_S)
        while True:
            try:
                conn, _ = srv.accept()                    # idle INSIDE the loop (round-1 I3)
            except TimeoutError:
                break                                     # idle-exit
            serve_connection(conn, token, read_store, embedder)
        return 0
    finally:
        stop.set()
        if rec is not None:
            rec.join(timeout=2)
        if read_store is not None:
            try:
                read_store.close()
            except Exception:
                pass
        if write_store is not None:
            try:
                write_store.close()
            except Exception:
                pass
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        runtime.remove_runtime(rt)                        # remove file...
        runtime.release_lock(lock)                        # ...release lock LAST (round-1 I3)
