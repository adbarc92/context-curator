"""Store interface — DESIGN.md §6. Frozen; implementations must satisfy the
contract suite in tests/test_store_contract.py."""
from __future__ import annotations

from abc import ABC, abstractmethod

from context_curator.models import Chunk


class Store(ABC):
    @abstractmethod
    def store(
        self,
        key: str,
        content: str,
        tags: list[str] | None = None,
        ttl_s: int | None = 86400,
        pin: bool = False,
        source: str = "tool:read",
        provenance: str | None = None,
    ) -> str:
        """Write/offload a chunk. Stores the embedder's vector, or NULL when the embedder
        produces None (NullEmbedder — backfilled later). Returns the key."""

    @abstractmethod
    def retrieve(self, key: str) -> Chunk | None:
        """Exact fetch. Returns None if absent, expired, or outside the allowed scope."""

    @abstractmethod
    def query(
        self,
        task_context: str,
        tags: list[str] | None = None,
        k: int = 10,
        token_budget: int | None = None,
        distinct_content: bool = False,
    ) -> list[Chunk]:
        """Ranked retrieval, with content. v1 ranks by recency (M3 adds similarity).
        Never returns chunks outside the allowed scope. With `distinct_content`, a chunk whose
        content equals a higher-ranked one is skipped before k/budget apply (live chunks are
        keyed per tool call, so an unchanged re-read is a new row). Off by default: the replay
        recency arm reads this method and its published numbers must not move."""

    @abstractmethod
    def all_live_chunks(self) -> list[Chunk]:
        """ALL non-expired chunks in recency order (seq DESC), scope-enforced, with NO
        k/token_budget/tag truncation. The policy's full candidate source (DESIGN §6)."""

    def live_chunks_for_onload(self, pool_chars: int) -> list[Chunk]:
        """Newest-first live chunks up to `pool_chars` of content for the stickiness onload hot
        path. Implementations may project out embeddings and stop streaming once `pool_chars` is
        reached; default delegates to `all_live_chunks()`."""
        return self.all_live_chunks()

    @abstractmethod
    def list(self, prefix: str) -> list[str]:
        """Enumerate keys under `prefix` (debug/inspection). Scope-constrained."""

    @abstractmethod
    def evict(self, key: str) -> bool:
        """Remove a chunk from the STORE (not the context window). True if removed."""

    @abstractmethod
    def pin(self, key: str) -> bool:
        """Mark a chunk pinned (never expires). True if the chunk exists."""
