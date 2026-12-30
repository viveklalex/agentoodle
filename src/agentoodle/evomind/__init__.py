"""EvoMind Cognitive Foundation — Unified Architecture inside Agentoodle.

Phases implemented cleanly on top of PostgreSQL (+ optional pgvector) + local/MinIO cold store:
- contracts: Typed Pydantic v2 schemas, bi-temporal provenance, taint, cell IDs, and Storage/Event/Object protocols.
- storage:   Append-only SQLAlchemy models (evomind_*), LocalObjectStore (MinIO-compatible hook), Outbox, HybridEmbedder.
- wem:       World Evolution Model (canonical entities, bi-temporal assertion ledger, evidence, time-travel state).
- cdm:       Causal Decision Mesh (conditional DecisionPatch registry, applicability, exclusions, conflict resolution).
- ple:       Policy Learning & Evolution (anti-autophagy eval gate, taint guard, shadow->validated->rollback).
- capabilities: HMAC-SHA256 attenuated delegation tokens (child strictly <= parent, O(1) verification outside LLM).
- context:   Unified Context Assembly Engine (Identity + Memory + WEM + CDM + Experience under strict token budget).
- consolidate: VoI consolidation, expiry sweep, cold-tier archival, and sanitized collective promotion.
"""
from __future__ import annotations

__all__ = [
    "assurance",
    "capabilities",
    "cdm",
    "consolidate",
    "context",
    "contradictions",
    "contracts",
    "fast_path",
    "flywheel",
    "habits",
    "listed",
    "ple",
    "rules",
    "situation",
    "storage",
    "texts",
    "utils",
    "wem",
    "work",
]
