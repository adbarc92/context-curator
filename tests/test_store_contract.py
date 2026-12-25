import pytest

from context_curator.models import Chunk


def test_store_returns_key_and_retrieve_roundtrips(store):
    key = store.store("shared:contracts:auth", "POST /login -> {token}", tags=["auth"])
    assert key == "shared:contracts:auth"
    got = store.retrieve(key)
    assert isinstance(got, Chunk)
    assert got.content == "POST /login -> {token}"
    assert got.tags == ["auth"]


def test_store_computes_embedding_at_write_time(store):
    store.store("k1", "some content tokens", tags=[])
    got = store.retrieve("k1")
    assert got.embedding is not None
    assert len(got.embedding) > 0


def test_retrieve_missing_returns_none(store):
    assert store.retrieve("does:not:exist") is None


def test_overwrite_updates_content(store):
    store.store("k1", "v1")
    store.store("k1", "v2")
    assert store.retrieve("k1").content == "v2"


def test_evict_removes(store):
    store.store("k1", "v1")
    assert store.evict("k1") is True
    assert store.retrieve("k1") is None
    assert store.evict("k1") is False  # already gone


def test_pin_sets_pin_flag(store):
    store.store("k1", "v1", pin=False)
    assert store.pin("k1") is True
    assert store.retrieve("k1").pin is True
    assert store.pin("missing") is False


def test_list_returns_keys_under_prefix(store):
    store.store("shared:contracts:a", "x")
    store.store("shared:contracts:b", "y")
    store.store("session:s1:turn_log", "z")
    keys = set(store.list("shared:contracts"))
    assert keys == {"shared:contracts:a", "shared:contracts:b"}


def test_list_prefix_is_boundary_aware(store):
    # a sibling key that shares a string prefix but not a path boundary must NOT match
    store.store("shared:contracts:a", "x")
    store.store("shared:contractsX:c", "y")  # prefix collision
    assert set(store.list("shared:contracts")) == {"shared:contracts:a"}


def test_query_returns_chunks_with_content(store):
    store.store("k1", "alpha", tags=["x"])
    store.store("k2", "beta", tags=["x"])
    results = store.query("anything", tags=["x"], k=10)
    assert all(isinstance(r, Chunk) for r in results)
    assert {r.content for r in results} == {"alpha", "beta"}


def test_query_tag_filter(store):
    store.store("k1", "alpha", tags=["keep"])
    store.store("k2", "beta", tags=["drop"])
    results = store.query("anything", tags=["keep"], k=10)
    assert [r.key for r in results] == ["k1"]


def test_query_respects_k(store):
    for i in range(5):
        store.store(f"k{i}", f"content {i}", tags=["t"])
    assert len(store.query("anything", tags=["t"], k=3)) == 3


def test_query_token_budget_trims(store):
    # each content is ~25 chars => ~6 tokens via len//4
    for i in range(5):
        store.store(f"k{i}", "x" * 100, tags=["t"])
    # budget of 30 tokens => 100-char (25-token) chunks: only 1 fits
    results = store.query("anything", tags=["t"], k=10, token_budget=30)
    assert len(results) == 1


def test_list_includes_exact_prefix_key(store):
    store.store("shared:contracts", "root")
    store.store("shared:contracts:a", "child")
    assert set(store.list("shared:contracts")) == {"shared:contracts", "shared:contracts:a"}


# --- scope-enforcement contract (scoped_store fixture, allowed_prefix=proj:a) ---
def _seed_cross_tenant(store_factory, tmp_path, items):
    """Seed both in-scope (`proj:a:*`) and out-of-scope (`proj:b:*`) rows and return a scoped
    view (`allowed_prefix='proj:a'`). For SQLite an unscoped writer seeds the shared DB file; for
    InMemoryStore we seed an unscoped instance then narrow its `_allowed_prefix`."""
    unscoped = store_factory(tmp_path, allowed_prefix=None)
    for key, content, tags in items:
        unscoped.store(key, content, tags=tags)
    if hasattr(unscoped, "_conn"):
        unscoped.close()
        return store_factory(tmp_path, allowed_prefix="proj:a")
    unscoped._allowed_prefix = "proj:a"
    return unscoped


def test_scoped_store_rejects_out_of_scope_write(scoped_store):
    scoped_store.store("proj:a:doc", "mine")
    with pytest.raises(PermissionError):
        scoped_store.store("proj:b:doc", "theirs")


def test_scoped_evict_and_pin_reject_out_of_scope(store_factory, tmp_path):
    scoped = _seed_cross_tenant(
        store_factory, tmp_path, [("proj:a:doc", "mine", []), ("proj:b:doc", "theirs", [])]
    )
    assert scoped.evict("proj:b:doc") is False
    assert scoped.pin("proj:b:doc") is False
    # Verify the out-of-scope row was neither deleted nor mutated
    if hasattr(scoped, "_conn"):
        chk = store_factory(tmp_path, allowed_prefix=None)
        got = chk.retrieve("proj:b:doc")
        chk.close()
    else:
        scoped._allowed_prefix = None
        got = scoped.retrieve("proj:b:doc")
    assert got is not None and got.pin is False


def test_scoped_retrieve_blocks_out_of_scope(store_factory, tmp_path):
    scoped = _seed_cross_tenant(
        store_factory, tmp_path, [("proj:a:doc", "mine", []), ("proj:b:doc", "theirs", [])]
    )
    assert scoped.retrieve("proj:a:doc").content == "mine"
    assert scoped.retrieve("proj:b:doc") is None


def test_scoped_query_never_returns_out_of_scope(store_factory, tmp_path):
    scoped = _seed_cross_tenant(
        store_factory, tmp_path, [("proj:a:1", "mine", ["t"]), ("proj:b:1", "theirs", ["t"])]
    )
    assert {c.key for c in scoped.query("x", tags=["t"], k=100)} == {"proj:a:1"}


def test_scoped_list_never_returns_out_of_scope(store_factory, tmp_path):
    scoped = _seed_cross_tenant(
        store_factory, tmp_path, [("proj:a:1", "mine", []), ("proj:b:1", "theirs", [])]
    )
    assert scoped.list("proj") == ["proj:a:1"]


def test_list_escapes_sql_like_wildcards(store):
    store.store("proj:my_app:a", "x")
    store.store("proj:myXapp:a", "y")
    store.store("proj:100%:a", "z")
    store.store("proj:100X:a", "w")
    assert store.list("proj:my_app") == ["proj:my_app:a"]
    assert store.list("proj:100%") == ["proj:100%:a"]


def test_query_orders_by_write_recency(store):
    store.store("a", "x")
    store.store("b", "x")
    store.store("c", "x")
    assert [c.key for c in store.query("q", k=10)] == ["c", "b", "a"]
    store.store("a", "x2")  # re-store moves a to front on both backends
    assert [c.key for c in store.query("q", k=10)] == ["a", "c", "b"]


def test_expired_chunk_absent_on_retrieve(store):
    store.store("k", "v", ttl_s=0)          # expires immediately
    assert store.retrieve("k") is None       # now true on BOTH backends (TTL parity)


def test_expired_chunk_excluded_from_query(store):
    store.store("live", "x", ttl_s=3600)
    store.store("dead", "x", ttl_s=0)
    assert {c.key for c in store.query("q", k=10)} == {"live"}


def test_all_live_chunks_full_set_recency_ordered(store):
    store.store("a", "x")
    store.store("b", "x")
    store.store("c", "x")
    assert [c.key for c in store.all_live_chunks()] == ["c", "b", "a"]


def test_all_live_chunks_excludes_expired(store):
    store.store("live", "x", ttl_s=3600)
    store.store("dead", "x", ttl_s=0)
    assert {c.key for c in store.all_live_chunks()} == {"live"}


def test_all_live_chunks_not_truncated(store):
    for i in range(50):
        store.store(f"k{i}", "x")
    assert len(store.all_live_chunks()) == 50   # NOT limited by query's k


def test_all_live_chunks_scope_enforced(store_factory, tmp_path):
    scoped = _seed_cross_tenant(
        store_factory, tmp_path, [("proj:a:1", "x", []), ("proj:b:1", "x", [])]
    )
    assert {c.key for c in scoped.all_live_chunks()} == {"proj:a:1"}


def test_query_distinct_content_keeps_the_newest_copy_and_still_fills_k(store):
    # Live chunks are keyed per tool call, so an unchanged file read 3 times is 3 rows.
    store.store("k1", "same text", tags=["t"])
    store.store("k2", "other text", tags=["t"])
    store.store("k3", "same text", tags=["t"])
    store.store("k4", "same text", tags=["t"])
    assert [c.key for c in store.query("q", tags=["t"], k=2, distinct_content=True)] == \
        ["k4", "k2"]


def test_query_keeps_duplicates_by_default(store):
    # The replay recency arm reads Store.query; its published numbers must not move.
    store.store("k1", "same text")
    store.store("k2", "same text")
    assert [c.key for c in store.query("q", k=2)] == ["k2", "k1"]
