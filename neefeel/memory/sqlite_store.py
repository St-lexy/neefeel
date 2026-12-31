"""SQLite-backed `PersistentMemoryStore`: durable across restarts, scoped to one founder."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..state.store import CompanyStateStore
from .embeddings import EmbeddingFunction
from .persistent_store import MemoryRecord, PersistentMemoryStore, _cosine_similarity


class SQLitePersistentStore(PersistentMemoryStore):
    def __init__(self, state: CompanyStateStore, founder_id: str, embed_fn: EmbeddingFunction):
        self._state = state
        self._founder = founder_id
        self._embed = embed_fn

    async def upsert(self, namespace: str, key: str, text: str,
                     metadata: Optional[Dict[str, Any]] = None) -> None:
        self._state.put_vector(self._founder, namespace, key, text, metadata or {}, self._embed(text))

    async def get(self, namespace: str, key: str) -> Optional[MemoryRecord]:
        row = self._state.vector(self._founder, namespace, key)
        return MemoryRecord(key=key, text=row["text"], metadata=row["metadata"]) if row else None

    async def semantic_query(self, namespace: str, query_text: str, top_k: int = 5) -> List[MemoryRecord]:
        rows = self._state.vectors(self._founder, namespace)
        if not rows:
            return []
        q = self._embed(query_text)
        scored = [MemoryRecord(key=r["key"], text=r["text"], metadata=r["metadata"],
                               score=_cosine_similarity(q, r["embedding"])) for r in rows]
        scored.sort(key=lambda r: r.score or 0.0, reverse=True)
        return scored[:top_k]

    async def list_all(self, namespace: str) -> List[MemoryRecord]:
        return [MemoryRecord(key=r["key"], text=r["text"], metadata=r["metadata"])
                for r in self._state.vectors(self._founder, namespace)]
