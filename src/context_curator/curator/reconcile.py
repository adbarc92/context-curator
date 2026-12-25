"""Background backfill + one-time wrong-dim migration (design §5.2). Embeds OUTSIDE the write
transaction; touches ONLY `embedding` (never seq/created_at/expires_at). Subsumes cc-reembed."""
from __future__ import annotations

import json
import sqlite3
import threading
import traceback

from context_curator.curator.config import CURATOR_DEBUG
from context_curator.embeddings import Embedder
from context_curator.keys import is_within_scope
from context_curator.store.sqlite_store import SqliteStore, _escape_like


def migrate_wrong_dim_once(store: SqliteStore, *, dim: int) -> int:
    """One-time: NULL out any non-NULL embedding whose length != dim (old 256-dim rows), so the
    normal backfill re-embeds them. Gated by a cc_meta flag so it runs once per store."""
    conn = store._conn
    prefix = store._allowed_prefix
    flag_key = f"curator_dim_migrated:{prefix}" if prefix else "curator_dim_migrated"
    flag = conn.execute("SELECT value FROM cc_meta WHERE key=?", (flag_key,)).fetchone()
    if flag is not None and flag["value"] == str(dim):
        return 0
    if prefix is None:
        rows = conn.execute(
            "SELECT key, embedding FROM chunks WHERE embedding IS NOT NULL"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT key, embedding FROM chunks WHERE embedding IS NOT NULL "
            "AND (key = ? OR key LIKE ? ESCAPE '\\')",
            (prefix, _escape_like(prefix) + ":%"),
        ).fetchall()
    bad = [
        r["key"]
        for r in rows
        if is_within_scope(r["key"], prefix) and len(json.loads(r["embedding"])) != dim
    ]
    conn.execute("BEGIN IMMEDIATE")
    try:
        for key in bad:
            conn.execute("UPDATE chunks SET embedding=NULL WHERE key=?", (key,))
        conn.execute(
            "INSERT INTO cc_meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (flag_key, str(dim)),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.rollback()
        raise
    return len(bad)


def reconcile_once(store: SqliteStore, embedder: Embedder, *, batch: int) -> int:
    """One tick: SELECT up to `batch` NULL rows, embed them WITH NO LOCK HELD, then a single
    short BEGIN IMMEDIATE of per-row UPDATEs (embedding only). Returns rows updated."""
    conn = store._conn
    prefix = store._allowed_prefix
    if prefix is None:
        rows = conn.execute(
            "SELECT key, content FROM chunks WHERE embedding IS NULL LIMIT ?", (batch,)
        ).fetchall()
    else:
        raw_rows = conn.execute(
            "SELECT key, content FROM chunks WHERE embedding IS NULL "
            "AND (key = ? OR key LIKE ? ESCAPE '\\') LIMIT ?",
            (prefix, _escape_like(prefix) + ":%", batch),
        ).fetchall()
        rows = [r for r in raw_rows if is_within_scope(r["key"], prefix)]
    if not rows:
        return 0
    vecs = [(r["key"], embedder.embed(r["content"])) for r in rows]   # OUTSIDE the transaction
    conn.execute("BEGIN IMMEDIATE")
    try:
        for key, vec in vecs:
            if vec is not None:
                conn.execute(
                    "UPDATE chunks SET embedding=? WHERE key=?", (json.dumps(vec), key)
                )
        conn.execute("COMMIT")
    except Exception:
        conn.rollback()
        raise
    return sum(1 for _, v in vecs if v is not None)


def reconcile_loop(store: SqliteStore, embedder: Embedder, *, batch: int, interval_s: float,
                   stop: threading.Event) -> None:
    """Runs on the curator's reconcile thread until `stop` is set. Backs off on transient
    SQLITE_BUSY rather than letting capture eat the busy_timeout (round-2 C4b); unexpected errors
    are surfaced under CC_CURATOR_DEBUG instead of being swallowed forever."""
    while not stop.is_set():
        try:
            reconcile_once(store, embedder, batch=batch)
        except sqlite3.OperationalError:                # transient busy/locked -> retry next tick
            pass
        except Exception:                               # unexpected -> don't die, but make visible
            if CURATOR_DEBUG:
                traceback.print_exc()
        stop.wait(interval_s)
