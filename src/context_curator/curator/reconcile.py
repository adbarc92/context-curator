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
    """One-time: NULL out any non-NULL embedding whose length != dim (old 256-dim rows) or
    whose stored JSON is corrupt/non-list, so the normal backfill re-embeds them."""
    conn = store._conn
    prefix = store._allowed_prefix
    flag_key = f"curator_dim_migrated:{prefix}" if prefix else "curator_dim_migrated"
    with store._lock:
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
        bad: list[str] = []
        for r in rows:
            if not is_within_scope(r["key"], prefix):
                continue
            try:
                parsed = json.loads(r["embedding"])
                is_valid = isinstance(parsed, list) and len(parsed) == dim
            except (ValueError, TypeError):
                is_valid = False
            if not is_valid:
                bad.append(r["key"])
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
            if conn.in_transaction:
                conn.rollback()
            raise
        return len(bad)


def reconcile_once(store: SqliteStore, embedder: Embedder, *, batch: int) -> int:
    """One tick: SELECT up to `batch` NULL rows with their `seq`, embed them WITH NO LOCK HELD,
    then a single short BEGIN IMMEDIATE of conditional UPDATEs (`WHERE key=? AND seq=? AND
    embedding IS NULL`) so a concurrent rewrite is never stamped with a stale vector."""
    conn = store._conn
    prefix = store._allowed_prefix
    with store._lock:
        if prefix is None:
            rows = conn.execute(
                "SELECT key, content, seq FROM chunks WHERE embedding IS NULL LIMIT ?", (batch,)
            ).fetchall()
        else:
            # Exact prefix match, not LIKE: LIKE is ASCII case-insensitive, so `proj:A` rows could
            # fill every LIMIT-ed batch for scope `proj:a` and starve its own rows forever.
            child_prefix = prefix + ":"
            raw_rows = conn.execute(
                "SELECT key, content, seq FROM chunks WHERE embedding IS NULL "
                "AND (key = ? OR substr(key, 1, ?) = ?) LIMIT ?",
                (prefix, len(child_prefix), child_prefix, batch),
            ).fetchall()
            # Defence-in-depth: re-check scope in Python.
            rows = [r for r in raw_rows if is_within_scope(r["key"], prefix)]
    if not rows:
        return 0
    vecs = [
        (r["key"], r["seq"], r["content"], embedder.embed(r["content"]))
        for r in rows
    ]  # OUTSIDE lock/txn
    updated = 0
    with store._lock:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for key, seq, content, vec in vecs:
                if vec is not None:
                    cur = conn.execute(
                        "UPDATE chunks SET embedding=? "
                        "WHERE key=? AND seq=? AND content=? AND embedding IS NULL",
                        (json.dumps(vec), key, seq, content),
                    )
                    updated += cur.rowcount
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
    return updated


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
