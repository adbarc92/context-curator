"""Deterministic offline hot-path benchmark for ContextCurator (Wave 7 perf-audit).

Run BEFORE and AFTER optimizations with the same frozen workload so speedup ratios are
apples-to-apples. Prints a human summary and JSON metrics to stdout.
"""
from __future__ import annotations

import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from context_curator.bm25 import bm25_scores
from context_curator.curator import runtime
from context_curator.embeddings import NullEmbedder
from context_curator.entities import entity_tags
from context_curator.hooks import user_prompt_submit as ups
from context_curator.store.sqlite_store import SqliteStore

_WORDS = [f"w{i}" for i in range(5000)] + ["def", "return", "import", "class", "self", "the"]
_PATHS = [f"/repo/src/mod{i}/file{j}.py" for i in range(30) for j in range(6)]


def _median_ms(fn, runs: int) -> float:
    samples = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(samples)


def _seed_large_db(db_path: Path, n_live: int = 2000, n_expired: int = 400) -> dict[str, str]:
    rng = random.Random(42)
    store = SqliteStore(db_path=str(db_path), embedder=NullEmbedder())
    # Pre-build a deterministic 384-dim JSON embedding (~8 KB) to mirror a bge-backfilled DB.
    emb_json = json.dumps([round((i % 97) * 0.0103, 6) for i in range(384)])
    docs_sample: dict[str, str] = {}

    conn = store._conn
    conn.execute("BEGIN IMMEDIATE")
    seq = 0
    for i in range(n_expired):
        seq += 1
        body = " ".join(rng.choice(_WORDS) for _ in range(200))
        conn.execute(
            """INSERT INTO chunks
               (key, content, tags, source, created_at, last_onloaded_at, pin,
                ttl_s, provenance, embedding, expires_at, seq)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                f"session:old:tool:exp{i}",
                body,
                json.dumps(["read"]),
                "tool:Read",
                "2020-01-01T00:00:00+00:00",
                None,
                0,
                60,
                "old",
                emb_json,
                "2020-01-01T00:01:00+00:00",
                seq,
            ),
        )
    for i in range(n_live):
        seq += 1
        n_words = min(int(rng.lognormvariate(6.4, 0.8)), 3000)
        body = " ".join(rng.choice(_WORDS) for _ in range(max(40, n_words)))
        tags = ["read", *entity_tags({rng.choice(_PATHS)})] if rng.random() < 0.65 else ["bash"]
        key = f"session:x:tool:live{i}"
        if i >= n_live - 900:
            docs_sample[key] = body
        conn.execute(
            """INSERT INTO chunks
               (key, content, tags, source, created_at, last_onloaded_at, pin,
                ttl_s, provenance, embedding, expires_at, seq)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                key,
                body,
                json.dumps(tags),
                "tool:Read",
                "2099-01-01T00:00:00+00:00",
                None,
                0,
                86400,
                "x",
                emb_json,
                "2099-01-02T00:00:00+00:00",
                seq,
            ),
        )
    conn.execute("COMMIT")
    store.close()
    return docs_sample


def _bench_pre_tool_use_import(runs: int = 5) -> float:
    code = (
        "import time; t0 = time.perf_counter(); "
        "import context_curator.hooks.pre_tool_use; "
        "print((time.perf_counter() - t0) * 1000.0)"
    )
    samples = []
    for _ in range(runs):
        r = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
        )
        samples.append(float(r.stdout.strip()))
    return statistics.median(samples)


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path = tmp / "bench.db"
        docs_sample = _seed_large_db(db_path, n_live=2000, n_expired=400)

        os.environ["CC_DB_PATH"] = str(db_path)
        os.environ["CC_CURATOR_ONLOAD"] = "0"
        # Prevent spawning a background daemon while measuring the hook path.
        orig_spawn = runtime.spawn_detached
        spawn_calls = [0]

        def _fake_spawn(_db: str) -> None:
            spawn_calls[0] += 1

        runtime.spawn_detached = _fake_spawn  # type: ignore[assignment]
        ups.runtime.spawn_detached = _fake_spawn  # type: ignore[assignment]

        try:
            store = SqliteStore(db_path=str(db_path), embedder=NullEmbedder())
            short_prompt = "fix the w12 w400 import in mod3"
            long_prompt = " ".join(random.Random(1).choices(_WORDS, k=3000))

            # 1a. UserPromptSubmit hot path (short prompt, 2000 live + 400 expired + 384d blobs)
            ups_short_ms = _median_ms(
                lambda: ups.handle(
                    {"prompt": short_prompt, "hook_event_name": "UserPromptSubmit"}, store
                ),
                runs=5,
            )

            # 1b. UserPromptSubmit hot path (3000-word prompt)
            ups_long_ms = _median_ms(
                lambda: ups.handle(
                    {"prompt": long_prompt, "hook_event_name": "UserPromptSubmit"}, store
                ),
                runs=3,
            )

            # 1c. Pure bm25_scores on 900 realistic docs (short and long prompts)
            bm25_short_ms = _median_ms(lambda: bm25_scores(short_prompt, docs_sample), runs=5)
            bm25_long_ms = _median_ms(lambda: bm25_scores(long_prompt, docs_sample), runs=3)

            # 2. PostToolUse write path: 200 sequential store.store(...) writes
            def _write_200() -> None:
                for i in range(200):
                    store.store(
                        f"session:w:tool:b{i}",
                        f"tool output payload {i} " + ("x" * 200),
                        tags=["bash"],
                        ttl_s=86400,
                        source="tool:Bash",
                        provenance="w",
                    )

            write_200_ms = _median_ms(_write_200, runs=3)
            store.close()

            # 3. SqliteStore cold reopen overhead x20
            def _open_20() -> None:
                for _ in range(20):
                    s = SqliteStore(db_path=str(db_path), embedder=NullEmbedder())
                    s.close()

            open_20_ms = _median_ms(_open_20, runs=3)

            # 4. PreToolUse cold import latency
            pre_import_ms = _bench_pre_tool_use_import(runs=5)

            # 5. Windows pid_alive(os.getpid())
            pid = os.getpid()
            pid_alive_ms = _median_ms(lambda: runtime.pid_alive(pid), runs=5)

            metrics = {
                "ups_short_2000_chunks_384d_ms": round(ups_short_ms, 2),
                "ups_long_3000w_2000_chunks_384d_ms": round(ups_long_ms, 2),
                "bm25_900docs_short_ms": round(bm25_short_ms, 2),
                "bm25_900docs_long_3000w_ms": round(bm25_long_ms, 2),
                "post_tool_use_200_writes_ms": round(write_200_ms, 2),
                "sqlite_store_open_x20_ms": round(open_20_ms, 2),
                "pre_tool_use_cold_import_ms": round(pre_import_ms, 2),
                "pid_alive_current_pid_ms": round(pid_alive_ms, 4),
                "dark_curator_spawn_calls": spawn_calls[0],
            }
            print(json.dumps(metrics, indent=2))
        finally:
            runtime.spawn_detached = orig_spawn  # type: ignore[assignment]
            ups.runtime.spawn_detached = orig_spawn  # type: ignore[assignment]


if __name__ == "__main__":
    main()
