"""Storage Backend: WHERE memory physically lives — deliberately separate from Memory Domains (logical organisation).

A new domain never creates a new database: every domain is just a row + a centroid. The engine talks to this
interface only, so the relational, vector and graph parts can move to dedicated stores (e.g. Qdrant for vectors,
NebulaGraph for the graph) by adding a backend class — without touching the engine or the domains.

PostgresBackend (default) keeps all three in the encrypted owner vault:
  relational → owner_memories / memory_domains        vector → JSON embeddings + cosine in Python
  graph      → memory_entities / memory_relations / memory_mentions"""
from __future__ import annotations

import os
import uuid
from functools import lru_cache
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from agentoodle.overseer.vault.store import MemoryMention, MemoryRelation, OwnerMemory, vault_url
from agentoodle.llm.embeddings import _ollama
from agentoodle.llm.embeddings import cosine


@lru_cache
def embedding_model() -> str | None:
    """No hard-coded model: the Model registry's embedding role, else OVERSEER_EMBED_MODEL, else the first embedding
    model installed in Ollama."""
    import httpx
    from agentoodle.llm import registry
    chosen = registry.role_target("embedding")
    if chosen is not None:
        return chosen.model
    if not registry.local_default_allowed():
        return None
    configured = os.environ.get("OVERSEER_EMBED_MODEL")
    if configured:
        return configured
    try:
        names = [m["name"] for m in httpx.get(f"{_ollama()}/api/tags", timeout=10).json().get("models", [])]
    except Exception:  # noqa: BLE001
        return None
    for n in names:
        if "embed" in n.lower():
            return n
    return None


def embed(text: str) -> list[float] | None:
    import httpx
    from agentoodle.llm import embeddings, registry
    if registry.role_target("embedding") is not None:          # the Model registry's embedding model
        vecs = embeddings.embed_many([text[:4000]]) if text.strip() else None
        return vecs[0] if vecs else None
    model = embedding_model()
    if not model or not text.strip():
        return None
    try:
        r = httpx.post(f"{_ollama()}/api/embeddings", json={"model": model, "prompt": text[:4000]}, timeout=30)
        v = r.json().get("embedding")
        return v if isinstance(v, list) and v else None
    except Exception:  # noqa: BLE001
        return None


class StorageBackend(Protocol):
    def vector_search(self, db: Session, vector: list[float], *, domain_ids: list[uuid.UUID] | None, limit: int) -> list[tuple[float, OwnerMemory]]: ...
    def neighbours(self, db: Session, entity_id: uuid.UUID) -> list[MemoryRelation]: ...
    def memory_entities(self, db: Session, memory_id: uuid.UUID) -> list[uuid.UUID]: ...


class PostgresBackend:
    name = "postgresql"

    def vector_search(self, db: Session, vector: list[float], *, domain_ids: list[uuid.UUID] | None = None,
                      limit: int = 10) -> list[tuple[float, OwnerMemory]]:
        stmt = select(OwnerMemory).where(OwnerMemory.status.in_(["active", "needs_confirmation"]), OwnerMemory.embedding.is_not(None))
        if domain_ids is not None:
            stmt = stmt.where(OwnerMemory.domain_id.in_(domain_ids))
        scored = [(cosine(vector, m.embedding), m) for m in db.scalars(stmt)]
        scored.sort(key=lambda x: -x[0])
        return scored[:limit]

    def neighbours(self, db: Session, entity_id: uuid.UUID) -> list[MemoryRelation]:
        return list(db.scalars(select(MemoryRelation).where(
            (MemoryRelation.src_entity == entity_id) | (MemoryRelation.dst_entity == entity_id), MemoryRelation.valid_to.is_(None))))

    def memory_entities(self, db: Session, memory_id: uuid.UUID) -> list[uuid.UUID]:
        return list(db.scalars(select(MemoryMention.entity_id).where(MemoryMention.memory_id == memory_id)))


def backend() -> StorageBackend:
    kind = os.environ.get("OVERSEER_MEMORY_BACKEND", "postgresql")
    if kind != "postgresql":
        raise RuntimeError(f"memory backend '{kind}' is not installed (available: postgresql)")
    return PostgresBackend()


def info() -> dict[str, Any]:
    return {"backend": make_url(vault_url()).get_backend_name(), "embedding_model": embedding_model(),
            "note": "one storage backend for all domains; domains are logical, not databases"}
