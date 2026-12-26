"""SQLite-backed Store (DESIGN.md §4.1, §5). Embedded, no daemon. Tenant scope
is enforced in SQL; tag filtering happens in Python (adequate at single-machine
scale). Embeddings serialize as JSON text (cosine ranking is M3)."""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from context_curator.bm25 import _B, _K1, _KEEP, _tok
from context_curator.embeddings import Embedder
from context_curator.entities import entities_from_tags
from context_curator.keys import is_within_scope
from context_curator.models import Chunk, utcnow_iso
from context_curator.onload.format import rendered_body
from context_curator.onload.stickiness import refetch_counts
from context_curator.store.expiry import is_expired
from context_curator.store.interface import Store
from context_curator.tokens import estimate_tokens

_SCHEMA_VERSION = 4
_CONV_RE = re.compile(r"proj:[^:]+:conventions")

_BASE_DDL = """
CREATE TABLE IF NOT EXISTS chunks (
    key              TEXT PRIMARY KEY,
    content          TEXT NOT NULL,
    tags             TEXT NOT NULL,          -- JSON array
    source           TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    last_onloaded_at TEXT,
    pin              INTEGER NOT NULL,       -- 0/1
    ttl_s            INTEGER,                -- nullable
    provenance       TEXT,
    embedding        TEXT,                   -- JSON array
    expires_at       TEXT,                   -- precomputed, nullable; NULL when pinned/ttl NULL
    seq              INTEGER NOT NULL,       -- monotonic write order; recency ranks on this
    dl               INTEGER,                -- exact [a-z0-9]+ token count for BM25
    content_len      INTEGER                 -- exact len(content) without touching overflow pages
);
CREATE TABLE IF NOT EXISTS cc_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE INDEX IF NOT EXISTS idx_chunks_seq ON chunks(seq DESC);
CREATE INDEX IF NOT EXISTS idx_chunks_expires ON chunks(expires_at);
"""

_V4_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS idx_chunks_unindexed
    ON chunks(seq) WHERE dl IS NULL OR content_len IS NULL;
CREATE INDEX IF NOT EXISTS idx_chunks_onload ON chunks(
    pin, seq DESC, key, tags, source, created_at, ttl_s, provenance, expires_at, dl, content_len
);
"""


def _tok_bytes(content: str) -> list[bytes]:
    """Exact [a-z0-9]+ ASCII byte tokens (identical to bm25._tok, zero str alloc per token)."""
    return content.lower().encode("utf-8", "surrogatepass").translate(_KEEP).split()


def _escape_like(prefix: str) -> str:
    """Escape SQL LIKE wildcards (`\\`, `%`, `_`) for use with `ESCAPE '\\'`."""
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _compute_expires_at(created_at: str, ttl_s: int | None, pin: bool) -> str | None:
    if pin or ttl_s is None:
        return None
    base = datetime.fromisoformat(created_at)
    return (base + timedelta(seconds=ttl_s)).isoformat()


def _now() -> datetime:
    return datetime.now(UTC)


class SqliteStore(Store):
    def __init__(self, db_path: str, embedder: Embedder, allowed_prefix: str | None = None) -> None:
        parent = Path(db_path).parent
        if str(parent):
            parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None (autocommit): store() uses an explicit, version-proof
        # BEGIN IMMEDIATE for race-free seq; busy_timeout handles writer contention; WAL
        # allows concurrent readers. check_same_thread=False + RLock serializes FastMCP threads.
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False,
                                     isolation_level=None, timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        for attempt in range(5):
            try:
                ver = self._conn.execute("PRAGMA user_version").fetchone()[0]
                if ver < _SCHEMA_VERSION:
                    self._conn.execute("PRAGMA journal_mode=WAL")
                    self._conn.executescript(_BASE_DDL)
                    cols = {
                        r[1] for r in self._conn.execute("PRAGMA table_info(chunks)").fetchall()
                    }
                    for col_name, col_ddl in (
                        ("dl", "ALTER TABLE chunks ADD COLUMN dl INTEGER"),
                        ("content_len", "ALTER TABLE chunks ADD COLUMN content_len INTEGER"),
                    ):
                        if col_name not in cols:
                            try:
                                self._conn.execute(col_ddl)
                            except sqlite3.OperationalError as e:
                                if "duplicate column name" not in str(e).lower():
                                    raise
                    self._conn.executescript(_V4_INDEX_DDL)
                    self._conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                # O(1) partial-index check: backfill only if raw SQL inserted unindexed rows.
                if self._conn.execute(
                    "SELECT 1 FROM chunks WHERE dl IS NULL OR content_len IS NULL LIMIT 1"
                ).fetchone() is not None:
                    self._backfill_terms_unlocked()
                break
            except sqlite3.OperationalError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
        self._embedder = embedder
        self._allowed_prefix = allowed_prefix

    def _backfill_terms_unlocked(self) -> None:
        rows = self._conn.execute(
            "SELECT rowid, content FROM chunks WHERE dl IS NULL OR content_len IS NULL"
        ).fetchall()
        if not rows:
            return
        computed = [(len(_tok_bytes(row[1])), len(row[1]), row[0]) for row in rows]
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.executemany(
                "UPDATE chunks SET dl = ?, content_len = ? "
                "WHERE rowid = ? AND (dl IS NULL OR content_len IS NULL)",
                computed,
            )
            self._conn.execute("COMMIT")
        except Exception:
            if self._conn.in_transaction:
                self._conn.rollback()
            raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- helpers -----------------------------------------------------------
    def _row_to_chunk(self, row: sqlite3.Row) -> Chunk:
        return Chunk(
            key=row["key"],
            content=row["content"],
            tags=json.loads(row["tags"]),
            source=row["source"],
            created_at=row["created_at"],
            last_onloaded_at=row["last_onloaded_at"],
            pin=bool(row["pin"]),
            ttl_s=row["ttl_s"],
            provenance=row["provenance"],
            embedding=json.loads(row["embedding"]) if row["embedding"] else None,
        )

    def _is_expired(self, row: sqlite3.Row, now: datetime | None = None) -> bool:
        return is_expired(row["created_at"], row["ttl_s"], bool(row["pin"]), now=now)

    # --- interface ---------------------------------------------------------
    def store(self, key: str, content: str, tags: list[str] | None = None,
              ttl_s: int | None = 86400, pin: bool = False,
              source: str = "tool:read", provenance: str | None = None) -> str:
        if not is_within_scope(key, self._allowed_prefix):
            raise PermissionError(
                f"key {key!r} is outside allowed scope {self._allowed_prefix!r}"
            )
        created_at = utcnow_iso()
        # Embed + count tokens BEFORE the lock/transaction so write lock is held minimally.
        embedding = self._embedder.embed(content)
        dl = len(_tok_bytes(content))
        chunk = Chunk(
            key=key, content=content, tags=list(tags or []), ttl_s=ttl_s, pin=pin,
            source=source, provenance=provenance, created_at=created_at, embedding=embedding,
        )
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute(
                    """INSERT INTO chunks
                       (key, content, tags, source, created_at, last_onloaded_at, pin,
                        ttl_s, provenance, embedding, expires_at, seq, dl, content_len)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(key) DO UPDATE SET
                         content=excluded.content, tags=excluded.tags, source=excluded.source,
                         created_at=excluded.created_at, pin=excluded.pin, ttl_s=excluded.ttl_s,
                         provenance=excluded.provenance, embedding=excluded.embedding,
                         expires_at=excluded.expires_at, seq=excluded.seq, dl=excluded.dl,
                         content_len=excluded.content_len""",
                    (
                        key, content, json.dumps(chunk.tags), source, created_at, None,
                        1 if pin else 0, ttl_s, provenance,
                        json.dumps(chunk.embedding) if chunk.embedding is not None else None,
                        _compute_expires_at(created_at, ttl_s, pin),
                        self._conn.execute(
                            "SELECT COALESCE(MAX(seq), 0) + 1 FROM chunks"
                        ).fetchone()[0],
                        dl,
                        len(content),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.rollback()
                raise
        return key

    def retrieve(self, key: str) -> Chunk | None:
        if not is_within_scope(key, self._allowed_prefix):
            return None
        with self._lock:
            row = self._conn.execute("SELECT * FROM chunks WHERE key = ?", (key,)).fetchone()
            if row is None:
                return None
            if self._is_expired(row):
                self.evict(key)  # lazy delete
                return None
            return self._row_to_chunk(row)

    def query(self, task_context: str, tags: list[str] | None = None,
              k: int = 10, token_budget: int | None = None,
              distinct_content: bool = False) -> list[Chunk]:
        now = _now()
        with self._lock:
            # tenant scope enforced in SQL with LIKE wildcards escaped
            if self._allowed_prefix is None:
                rows = self._conn.execute(
                    "SELECT * FROM chunks ORDER BY seq DESC"
                ).fetchall()
            else:
                p = self._allowed_prefix
                rows = self._conn.execute(
                    "SELECT * FROM chunks WHERE key = ? OR key LIKE ? ESCAPE '\\' "
                    "ORDER BY seq DESC",
                    (p, _escape_like(p) + ":%"),
                ).fetchall()
        out: list[Chunk] = []
        seen: set[str] = set()
        used = 0
        for row in rows:
            if self._is_expired(row, now=now):
                continue
            # Defence-in-depth: re-check scope in Python.
            if not is_within_scope(row["key"], self._allowed_prefix):
                continue
            c = self._row_to_chunk(row)
            if tags is not None and not set(tags).issubset(set(c.tags)):
                continue
            if distinct_content:
                if c.content in seen:
                    continue
                seen.add(c.content)
            if token_budget is not None:
                # first-fit: stop at the first chunk that would exceed the budget (intentional;
                # M3 may revisit). Recency order means newest-first wins the budget.
                t = estimate_tokens(c.content)
                if used + t > token_budget:
                    break
                used += t
            out.append(c)
            if len(out) >= k:
                break
        return out

    def all_live_chunks(self) -> list[Chunk]:
        now = _now()
        with self._lock:
            if self._allowed_prefix is None:
                rows = self._conn.execute("SELECT * FROM chunks ORDER BY seq DESC").fetchall()
            else:
                p = self._allowed_prefix
                rows = self._conn.execute(
                    "SELECT * FROM chunks WHERE key = ? OR key LIKE ? ESCAPE '\\' "
                    "ORDER BY seq DESC",
                    (p, _escape_like(p) + ":%"),
                ).fetchall()
        out: list[Chunk] = []
        for row in rows:
            if self._is_expired(row, now=now):
                continue
            if not is_within_scope(row["key"], self._allowed_prefix):
                continue
            out.append(self._row_to_chunk(row))
        return out

    def live_chunks_for_onload(self, pool_chars: int) -> list[Chunk]:
        """Column-projected streaming pool load for stickiness onload: walks `idx_chunks_seq`
        newest-first, skips the 8 KB `embedding` column and Pydantic validation, filters pins /
        conventions / expired rows, and stops as soon as `pool_chars` of content is collected."""
        now = _now()
        # 1-second safety margin guards ISO string microsecond formatting differences; exact
        # datetime expiry is verified per streamed row below.
        cutoff = (now - timedelta(seconds=1)).isoformat()
        with self._lock:
            if self._allowed_prefix is None:
                cur = self._conn.execute(
                    "SELECT key, content, tags, source, created_at, ttl_s, provenance "
                    "FROM chunks "
                    "WHERE pin = 0 AND (expires_at IS NULL OR expires_at >= ?) "
                    "ORDER BY seq DESC",
                    (cutoff,),
                )
            else:
                p = self._allowed_prefix
                cur = self._conn.execute(
                    "SELECT key, content, tags, source, created_at, ttl_s, provenance "
                    "FROM chunks "
                    "WHERE pin = 0 AND (expires_at IS NULL OR expires_at >= ?) "
                    "AND (key = ? OR key LIKE ? ESCAPE '\\') "
                    "ORDER BY seq DESC",
                    (cutoff, p, _escape_like(p) + ":%"),
                )
            out: list[Chunk] = []
            used = 0
            try:
                for row in cur:
                    key = row[0]
                    if self._allowed_prefix is not None and not is_within_scope(
                        key, self._allowed_prefix
                    ):
                        continue
                    if _CONV_RE.fullmatch(key):
                        continue
                    ttl_s = row[5]
                    created_at = row[4]
                    if ttl_s is not None and is_expired(created_at, ttl_s, False, now=now):
                        continue
                    content = row[1]
                    out.append(
                        Chunk.model_construct(
                            key=key,
                            content=content,
                            tags=json.loads(row[2]),
                            source=row[3],
                            created_at=created_at,
                            last_onloaded_at=None,
                            pin=False,
                            ttl_s=ttl_s,
                            provenance=row[6],
                            embedding=None,
                        )
                    )
                    used += len(content)
                    if used >= pool_chars:
                        break
            finally:
                cur.close()
        return out

    def stickiness_onload(
        self,
        prompt: str,
        *,
        k: int,
        token_budget: int | None,
        pool_chars: int,
    ) -> list[Chunk]:
        """Covering-index, bucket-pruned stickiness onload:
        1. Scans `idx_chunks_onload` (never touches `content` or 8 KB `embedding` overflow pages).
        2. Groups pool by `refetch_counts` descending.
        3. Queries `chunk_terms` ONLY for candidate `chunk_id`s in visited buckets + SQL `COUNT(*)`
           for exact pool `df` of matched terms — zero 200k-row transfers on 3,000-word prompts.
        """
        now = _now()
        cutoff = (now - timedelta(seconds=1)).isoformat()
        with self._lock:
            # O(1) partial-index check handles raw SQL inserts after __init__.
            if self._conn.execute(
                "SELECT 1 FROM chunks WHERE dl IS NULL OR content_len IS NULL LIMIT 1"
            ).fetchone() is not None:
                self._backfill_terms_unlocked()

            # Single WAL MVCC read snapshot across pool scan, COUNT(*), chunk_terms, and fetch.
            self._conn.execute("BEGIN")
            try:
                return self._stickiness_onload_in_txn(
                    prompt, k=k, token_budget=token_budget,
                    pool_chars=pool_chars, now=now, cutoff=cutoff,
                )
            finally:
                if self._conn.in_transaction:
                    self._conn.rollback()

    def _stickiness_onload_in_txn(
        self,
        prompt: str,
        *,
        k: int,
        token_budget: int | None,
        pool_chars: int,
        now: datetime,
        cutoff: str,
    ) -> list[Chunk]:
            if self._allowed_prefix is None:
                cur = self._conn.execute(
                    "SELECT rowid, key, tags, source, created_at, ttl_s, "
                    "provenance, dl, content_len "
                    "FROM chunks "
                    "WHERE pin = 0 AND (expires_at IS NULL OR expires_at >= ?) "
                    "ORDER BY seq DESC",
                    (cutoff,),
                )
            else:
                p = self._allowed_prefix
                cur = self._conn.execute(
                    "SELECT rowid, key, tags, source, created_at, ttl_s, "
                    "provenance, dl, content_len "
                    "FROM chunks "
                    "WHERE pin = 0 AND (expires_at IS NULL OR expires_at >= ?) "
                    "AND (key = ? OR key LIKE ? ESCAPE '\\') "
                    "ORDER BY seq DESC",
                    (cutoff, p, _escape_like(p) + ":%"),
                )
            newest: list[tuple[int, str, list[str], str, str, int | None, str | None, int]] = []
            used_chars = 0
            try:
                for row in cur:
                    key = row[1]
                    if self._allowed_prefix is not None and not is_within_scope(
                        key, self._allowed_prefix
                    ):
                        continue
                    if _CONV_RE.fullmatch(key):
                        continue
                    ttl_s = row[5]
                    created_at = row[4]
                    if ttl_s is not None and is_expired(created_at, ttl_s, False, now=now):
                        continue
                    newest.append(
                        (row[0], key, json.loads(row[2]), row[3], created_at, ttl_s, row[6], row[7])
                    )
                    used_chars += row[8]
                    if used_chars >= pool_chars:
                        break
            finally:
                cur.close()

            if not newest:
                return []

            # Reverse to oldest -> newest to match stickiness_select / stickiness_rank exactly.
            pool = list(reversed(newest))
            m = len(pool)
            counts = refetch_counts([entities_from_tags(item[2]) for item in pool])

            buckets: dict[int, list[int]] = {}
            for idx, cnt in enumerate(counts):
                buckets.setdefault(cnt, []).append(idx)
            sorted_cnts = sorted(buckets.keys(), reverse=True)

            q = _tok(prompt)
            q_bytes = [t.encode("ascii") for t in q]
            avgdl = (sum(item[7] for item in pool) / m) if m else 0.0
            qpos: dict[bytes, list[int]] = {}
            qfreq: dict[bytes, int] = {}
            qset: set[bytes] = set()
            q_prepared = False
            idf_cache: dict[bytes, float] = {}
            idf_computed = False
            content_cache: dict[int, str] = {}

            def prepare_q() -> None:
                nonlocal q_prepared
                if q_prepared:
                    return
                for pos, tb in enumerate(q_bytes):
                    qpos.setdefault(tb, []).append(pos)
                    qfreq[tb] = qfreq.get(tb, 0) + 1
                qset.update(qfreq.keys())
                q_prepared = True

            def load_contents(cids: list[int]) -> None:
                missing = [cid for cid in cids if cid not in content_cache]
                for start in range(0, len(missing), 500):
                    batch_cids = missing[start:start + 500]
                    ph = ",".join("?" for _ in batch_cids)
                    for cid, body in self._conn.execute(
                        f"SELECT rowid, content FROM chunks WHERE rowid IN ({ph})",
                        batch_cids,
                    ):
                        content_cache[cid] = body

            def bucket_tfs(idxs: list[int]) -> tuple[dict[int, dict[bytes, int]], set[bytes]]:
                cids = [pool[i][0] for i in idxs]
                load_contents(cids)
                tfs: dict[int, dict[bytes, int]] = {}
                matched_terms: set[bytes] = set()
                for cid in cids:
                    body = content_cache.get(cid)
                    if not body:
                        continue
                    toks = _tok_bytes(body)
                    if not toks:
                        continue
                    # Fast C-level filter: only count terms present in query.
                    hit = qset.intersection(toks)
                    if not hit:
                        continue
                    matched_terms.update(hit)
                    counts = Counter(toks)
                    tfs[cid] = {t: counts[t] for t in hit}
                return tfs, matched_terms

            def ensure_idf(matched: set[bytes]) -> None:
                nonlocal idf_computed
                if idf_computed or not matched:
                    return
                # Single C-level pass over the pool's contents computes exact pool df for every
                # query term (zero secondary inverted-index write amplification on store()).
                all_cids = [item[0] for item in pool]
                load_contents(all_cids)
                df: dict[bytes, int] = {}
                for cid in all_cids:
                    body = content_cache.get(cid)
                    if not body:
                        continue
                    for tb in qset.intersection(_tok_bytes(body)):
                        df[tb] = df.get(tb, 0) + 1
                for tb in qset:
                    n = df.get(tb, 0)
                    idf_cache[tb] = math.log((m - n + 0.5) / (n + 0.5) + 1.0) if n else 0.0
                idf_computed = True

            def exact_bm25(pool_idx: int, tfs: dict[int, dict[bytes, int]]) -> float:
                cid = pool[pool_idx][0]
                tf = tfs.get(cid)
                if not tf:
                    return 0.0
                dl = pool[pool_idx][7]
                norm = _K1 * (1 - _B + _B * (dl / avgdl if avgdl else 0.0))
                contrib = {}
                for tb, f in tf.items():
                    denom = f + norm
                    score_t = f * (_K1 + 1) / denom if denom else 0.0
                    contrib[tb] = idf_cache.get(tb, 0.0) * score_t
                s = 0.0
                for pos in sorted(pos for tb in tf for pos in qpos[tb]):
                    s += contrib[q_bytes[pos]]
                return s

            def fast_bm25(pool_idx: int, tfs: dict[int, dict[bytes, int]]) -> float:
                cid = pool[pool_idx][0]
                tf = tfs.get(cid)
                if not tf:
                    return 0.0
                dl = pool[pool_idx][7]
                norm = _K1 * (1 - _B + _B * (dl / avgdl if avgdl else 0.0))
                s = 0.0
                for tb, f in tf.items():
                    denom = f + norm
                    if denom:
                        s += qfreq[tb] * idf_cache.get(tb, 0.0) * (f * (_K1 + 1) / denom)
                return s

            def fetch_chunk(pool_idx: int) -> Chunk | None:
                cid, key, tags, source, created_at, ttl_s, provenance, _dl = pool[pool_idx]
                content = content_cache.get(cid)
                if content is None:
                    row = self._conn.execute(
                        "SELECT content FROM chunks WHERE rowid = ?", (cid,)
                    ).fetchone()
                    if row is None:
                        return None
                    content = row[0]
                    content_cache[cid] = content
                return Chunk.model_construct(
                    key=key,
                    content=content,
                    tags=tags,
                    source=source,
                    created_at=created_at,
                    last_onloaded_at=None,
                    pin=False,
                    ttl_s=ttl_s,
                    provenance=provenance,
                    embedding=None,
                )

            out: list[Chunk] = []
            seen_content: set[str] = set()
            used_tokens = 0
            budget_stopped = False

            def consume(indices: list[int]) -> None:
                nonlocal used_tokens, budget_stopped
                for pool_idx in indices:
                    c = fetch_chunk(pool_idx)
                    if c is None or c.content in seen_content:
                        continue
                    seen_content.add(c.content)
                    if token_budget is not None:
                        t = estimate_tokens(rendered_body(c))
                        if used_tokens + t > token_budget:
                            budget_stopped = True
                            break
                        used_tokens += t
                    out.append(c)
                    if len(out) >= k:
                        break

            for cnt in sorted_cnts:
                if budget_stopped or len(out) >= k:
                    break
                idxs = buckets[cnt]
                tail: list[int] = []
                if len(idxs) == 1:
                    ordered = idxs
                elif not q:
                    ordered = sorted(idxs, reverse=True)
                else:
                    prepare_q()
                    tfs, matched = bucket_tfs(idxs)
                    ensure_idf(matched)
                    if len(q) > 200 and len(idxs) > 40:
                        approx = [(fast_bm25(i, tfs), i) for i in idxs]
                        approx.sort(key=lambda pair: (-pair[0], -pair[1]))
                        need = max((k - len(out)) * 4, 32)
                        if len(approx) > need:
                            cutoff_score = approx[need - 1][0] - 1e-9
                            head = [i for sc, i in approx if sc >= cutoff_score]
                            tail = [i for sc, i in approx if sc < cutoff_score]
                            head.sort(key=lambda i: (-exact_bm25(i, tfs), -i))
                            ordered = head
                        else:
                            ordered = sorted(idxs, key=lambda i: (-exact_bm25(i, tfs), -i))
                    else:
                        ordered = sorted(idxs, key=lambda i: (-exact_bm25(i, tfs), -i))

                consume(ordered)
                if tail and not budget_stopped and len(out) < k:
                    tail.sort(key=lambda i: (-exact_bm25(i, tfs), -i))
                    consume(tail)
            return out

    def list(self, prefix: str) -> list[str]:
        # boundary-aware + LIKE-escaped: `shared:contracts` never matches `shared:contractsX`,
        # and wildcards (`%`, `_`, `\`) in `prefix` match literally.
        with self._lock:
            rows = self._conn.execute(
                "SELECT key FROM chunks WHERE key = ? OR key LIKE ? ESCAPE '\\'",
                (prefix, _escape_like(prefix) + ":%"),
            ).fetchall()
        return [
            r["key"]
            for r in rows
            if (r["key"] == prefix or r["key"].startswith(prefix + ":"))
            and is_within_scope(r["key"], self._allowed_prefix)
        ]

    def evict(self, key: str) -> bool:
        if not is_within_scope(key, self._allowed_prefix):
            return False
        with self._lock:
            cur = self._conn.execute("DELETE FROM chunks WHERE key = ?", (key,))
            return cur.rowcount > 0

    def pin(self, key: str) -> bool:
        if not is_within_scope(key, self._allowed_prefix):
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE chunks SET pin = 1, expires_at = NULL WHERE key = ?", (key,)
            )
            return cur.rowcount > 0


SWEEP_INTERVAL_S = 300


def sweep_expired(store: SqliteStore) -> int:
    """Rate-limited deletion of expired (non-pinned) chunks. At most one sweep per
    SWEEP_INTERVAL_S across processes (gated by cc_meta.last_sweep). Returns rows deleted."""
    conn = store._conn
    now = _now()
    with store._lock:
        row = conn.execute("SELECT value FROM cc_meta WHERE key = 'last_sweep'").fetchone()
        if row is not None:
            last = datetime.fromisoformat(row["value"])
            if (now - last).total_seconds() < SWEEP_INTERVAL_S:
                return 0
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "DELETE FROM chunks WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (now.isoformat(),),
            )
            conn.execute(
                "INSERT INTO cc_meta(key, value) VALUES ('last_sweep', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (now.isoformat(),),
            )
            conn.execute("COMMIT")
            return cur.rowcount
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
