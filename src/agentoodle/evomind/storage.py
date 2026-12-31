"""EvoMind Storage Layer: PostgreSQL (+ optional pgvector) ORM tables, Transactional Outbox,
Hybrid Embedder (reusing agentoodle.llm.embeddings), and Local/MinIO ObjectStore.

Works identically on PostgreSQL (production) and SQLite :memory: (unit tests).
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, event, inspect, text
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.db import Base, admin_engine, engine as default_engine
from agentoodle.evomind import seal
from agentoodle.evomind.contracts import EvoEvent, new_id, utcnow


# ---------------------------------------------------------------------------
# SQLAlchemy ORM models (strictly additive — zero modifications to legacy tables)
# ---------------------------------------------------------------------------
class EvoEntity(Base):
    __tablename__ = "evomind_entities"
    __table_args__ = (
        Index("ix_evomind_ent_lookup", "cell_id", "scope", "entity_type", "canonical_name"),
    )

    entity_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    scope: Mapped[str] = mapped_column(String(32), default="owner_private", index=True)
    entity_type: Mapped[str] = mapped_column(String(64), default="concept")
    canonical_name: Mapped[str] = mapped_column(seal.SealableText)
    aliases_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    attributes_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @classmethod
    def called(cls, name: str) -> Any:
        """The condition for a thing of this name, whether its name is locked or not."""
        return cls.canonical_name.in_([name, seal.secret(name)])


class EvoEvidence(Base):
    __tablename__ = "evomind_evidence"

    evidence_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    source_id: Mapped[str] = mapped_column(String(160), default="system")
    source_kind: Mapped[str] = mapped_column(String(48), default="tool")
    verifier: Mapped[str] = mapped_column(String(32), default="api_receipt")
    reliability: Mapped[float] = mapped_column(Float, default=0.7)
    taint: Mapped[str] = mapped_column(String(16), default="internal")
    summary: Mapped[str] = mapped_column(seal.SealableText, default="")
    artifact_ref: Mapped[str] = mapped_column(String(300), default="")
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvoAssertion(Base):
    """Bi-temporal append-only WEM assertion ledger."""
    __tablename__ = "evomind_assertions"
    __table_args__ = (
        Index("ix_evomind_assert_active", "cell_id", "entity_id", "predicate", "status"),
        Index("ix_evomind_assert_temporal", "cell_id", "valid_from", "valid_to"),
    )

    assertion_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    scope: Mapped[str] = mapped_column(String(32), default="owner_private", index=True)
    taint: Mapped[str] = mapped_column(String(16), default="internal", index=True)
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    predicate: Mapped[str] = mapped_column(String(120), index=True)
    value_json: Mapped[Any] = mapped_column(seal.SealableJSON, default=None)
    source_id: Mapped[str] = mapped_column(String(160), default="system")
    evidence_ids_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    confidence: Mapped[float] = mapped_column(Float, default=0.7)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(24), default="validated", index=True)
    superseded_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    namespace: Mapped[str] = mapped_column(String(120), default="general", index=True)
    kind: Mapped[str] = mapped_column(String(64), default="assertion", index=True)
    memory_tier: Mapped[str] = mapped_column(String(24), default="wem", index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(seal.SealableJSON, default=dict)
    embedding_json: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The one form (docs/evomind-unified-memory-plan.md, 2). Empty = nobody has looked at it yet (evomind/catalogue.py).
    domain: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)              # personal | work | world: which view shows it
    memory: Mapped[list[str]] = mapped_column(JSON, default=list)                                  # rows of the catalogue: "work.failures"; more than one is allowed
    cognitive_type: Mapped[str | None] = mapped_column(String(16), nullable=True)                  # episodic | semantic | procedural | prospective | reflective
    origin: Mapped[str | None] = mapped_column(String(16), nullable=True)                          # known | experienced | told | inferred: never mixed
    told_by: Mapped[str] = mapped_column(String(160), default="")                                  # owner, a person, an agent, a source
    privacy: Mapped[str] = mapped_column(String(20), default="internal", index=True)               # public | internal | personal | confidential | highly_sensitive
    shared_with: Mapped[list[str]] = mapped_column(JSON, default=list)                             # agents who may read this private one
    last_used: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    helped: Mapped[int] = mapped_column(Integer, default=0)
    hurt: Mapped[int] = mapped_column(Integer, default=0)

    @property
    def label(self) -> str:
        return str((self.metadata_json or {}).get("label") or self.predicate or "memory")

    @label.setter
    def label(self, title: str) -> None:
        self.metadata_json = {**(self.metadata_json or {}), "label": title[:240]}

    @property
    def content(self) -> dict[str, Any]:
        """What it says, always as a dict (a fact of the world model may be a plain value)."""
        return self.value_json if isinstance(self.value_json, dict) else {} if self.value_json is None else {"text": self.value_json}


@event.listens_for(EvoAssertion, "before_insert")
@event.listens_for(EvoAssertion, "before_update")
def _no_credentials(mapper, connection, row: EvoAssertion) -> None:
    """Whoever writes a memory: passwords, keys and tokens do not go in."""
    from agentoodle.evomind.utils import scrub_everything

    for name in ("value_json", "metadata_json"):
        was = getattr(row, name)
        if (clean := scrub_everything(was)) != was:
            setattr(row, name, clean)
    if row.privacy in seal.STRICT_CLASSES:                 # it is not to be read by whoever has the database alone
        row.value_json = seal.secret(row.value_json)
        if isinstance(title := (row.metadata_json or {}).get("label"), str):
            row.metadata_json = {**row.metadata_json, "label": seal.secret(title)}


class EvoCatalogue(Base):
    """The memories there are: rows the person can change, not branches in the program. The model may propose one more (status "proposed")."""
    __tablename__ = "evomind_catalogue"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)          # work.failures
    domain: Mapped[str] = mapped_column(String(16), index=True)
    name: Mapped[str] = mapped_column(String(120))
    holds: Mapped[str] = mapped_column(Text, default="")                    # what belongs in it, in words: this is what the model reads
    filled_from: Mapped[list[str]] = mapped_column(JSON, default=list)      # kinds of entries that belong here by what they are
    status: Mapped[str] = mapped_column(String(16), default="on")           # on | off | proposed
    proposed_by: Mapped[str] = mapped_column(String(120), default="")
    place: Mapped[int] = mapped_column(Integer, default=100)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvoLifecycle(Base):
    """Each change of the state of a memory: when, by whom and why."""
    __tablename__ = "evomind_lifecycle"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    assertion_id: Mapped[str] = mapped_column(String(64), index=True)
    before: Mapped[str] = mapped_column(String(24), default="")
    after: Mapped[str] = mapped_column(String(24), index=True)
    by: Mapped[str] = mapped_column(String(160), default="platform")
    why: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


@event.listens_for(EvoAssertion, "after_insert")
def _came(mapper, connection, row: EvoAssertion) -> None:
    connection.execute(EvoLifecycle.__table__.insert().values(id=new_id(), assertion_id=row.assertion_id, before="", after=row.status or "validated", by=(row.told_by or row.agent_id or row.source_id or "platform")[:160], why="", at=utcnow()))


@event.listens_for(EvoAssertion, "after_update")
def _became(mapper, connection, row: EvoAssertion) -> None:
    """Whoever changes the state of a memory, it is written down. `why` can be given with it: `row.why = …`."""
    was = inspect(row).attrs.status.history
    if was.has_changes():
        connection.execute(EvoLifecycle.__table__.insert().values(id=new_id(), assertion_id=row.assertion_id, before=str((was.deleted or [""])[0] or ""), after=row.status, by=str(getattr(row, "by", "") or "platform")[:160],
                                                                  why=str(getattr(row, "why", "") or ""), at=utcnow()))


class EvoVector(Base):
    """A memory's meaning as numbers (the embedding model), for finding it in other words. Made anew when its text or the model changes; goes with its memory."""
    __tablename__ = "evomind_vectors"

    assertion_id: Mapped[str] = mapped_column(String(64), ForeignKey("evomind_assertions.assertion_id", ondelete="CASCADE"), primary_key=True)
    model: Mapped[str] = mapped_column(String(200))
    text_hash: Mapped[str] = mapped_column(String(40))
    vector: Mapped[bytes] = mapped_column(LargeBinary)


class EvoDecisionPatch(Base):
    """CDM versioned causal decision patch."""
    __tablename__ = "evomind_decision_patches"
    __table_args__ = (
        Index("ix_evomind_patch_scope", "cell_id", "scope_key", "os_family", "status"),
    )

    patch_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    scope: Mapped[str] = mapped_column(String(32), default="agent_private", index=True)
    scope_key: Mapped[str] = mapped_column(String(120), default="scope:general", index=True)
    os_family: Mapped[str] = mapped_column(String(24), default="any")
    taint: Mapped[str] = mapped_column(String(16), default="internal", index=True)
    source_id: Mapped[str] = mapped_column(String(160), default="system")
    situation: Mapped[str] = mapped_column(Text)
    baseline: Mapped[str] = mapped_column(Text, default="")
    intervention: Mapped[str] = mapped_column(Text)
    mechanism: Mapped[str] = mapped_column(Text, default="")
    preconditions_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    exclusions_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    conflict_set_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    blast_radius: Mapped[str] = mapped_column(String(32), default="reversible_write")
    baseline_success_rate: Mapped[float] = mapped_column(Float, default=0.5)
    expected_improvement: Mapped[float] = mapped_column(Float, default=0.1)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    evidence_ids_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    drift_check_after_uses: Mapped[int] = mapped_column(Integer, default=25)
    eval_passed: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(24), default="candidate", index=True)
    embedding_json: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EvoOutcome(Base):
    """PLE outcome log backed by verifier provenance."""
    __tablename__ = "evomind_outcomes"
    __table_args__ = (
        Index("ix_evomind_outcome_patch", "cell_id", "patch_id", "recorded_at"),
    )

    outcome_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    patch_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    scope_key: Mapped[str] = mapped_column(String(120), default="scope:general")
    agent_id: Mapped[str] = mapped_column(String(80), default="")
    task_id: Mapped[str] = mapped_column(String(80), default="")
    succeeded: Mapped[bool] = mapped_column(Boolean, default=False)
    verifier: Mapped[str] = mapped_column(String(32), default="api_receipt")
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    diagnosis: Mapped[str] = mapped_column(Text, default="")
    side_effects_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvoOutboxEvent(Base):
    """Transactional idempotent outbox (swap dispatcher to Redpanda/Kafka later with zero cognitive changes)."""
    __tablename__ = "evomind_outbox"
    __table_args__ = (
        Index("ix_evomind_outbox_pub", "published", "occurred_at"),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(80), index=True)
    schema_version: Mapped[str] = mapped_column(String(16), default="1.0")
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    scope: Mapped[str] = mapped_column(String(32), default="agent_private")
    taint: Mapped[str] = mapped_column(String(16), default="internal")
    agent_id: Mapped[str] = mapped_column(String(80), default="")
    task_id: Mapped[str] = mapped_column(String(80), default="")
    correlation_id: Mapped[str] = mapped_column(String(80), default="")
    causation_id: Mapped[str] = mapped_column(String(80), default="")
    refs_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    published: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvoEdge(Base):
    """Typed relationship edge between EvoMind assertions or entities."""
    __tablename__ = "evomind_edges"
    __table_args__ = (
        Index("ix_evomind_edge_pair", "cell_id", "source_id", "target_id", "relationship"),
    )

    edge_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    target_id: Mapped[str] = mapped_column(String(64), index=True)
    relationship: Mapped[str] = mapped_column(String(100), index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvoNamespace(Base):
    """Isolated memory namespace (e.g., per integration connection or project)."""
    __tablename__ = "evomind_namespaces"

    name: Mapped[str] = mapped_column(String(120), primary_key=True)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    kind: Mapped[str] = mapped_column(String(48), default="integration")
    connection_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvoNamespacePermission(Base):
    """Agent read/write authorization for an EvoMind namespace."""
    __tablename__ = "evomind_permissions"
    __table_args__ = (
        Index("ix_evomind_perm_lookup", "namespace", "agent_id", "permission", unique=True),
    )

    perm_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    namespace: Mapped[str] = mapped_column(String(120), index=True)
    agent_id: Mapped[str] = mapped_column(String(64), index=True)
    permission: Mapped[str] = mapped_column(String(24), default="read")
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)
    granted_by: Mapped[str] = mapped_column(String(120), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvoContradiction(Base):
    """Detected contradiction between two EvoMind assertions (never silently overwritten)."""
    __tablename__ = "evomind_contradictions"

    contradiction_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    contradiction_type: Mapped[str] = mapped_column(String(32), index=True)
    assertion_a_id: Mapped[str] = mapped_column(String(64), index=True)
    assertion_b_id: Mapped[str] = mapped_column(String(64), index=True)
    winner_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="unresolved", index=True)
    resolution: Mapped[str] = mapped_column(String(80), default="preserved_both_claims")
    summary: Mapped[str] = mapped_column(Text, default="")
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvoRule(Base):
    """Conditional Knowledge & If-Then Rule Engine (versioned, governed, eval-gated)."""
    __tablename__ = "evomind_rules"
    __table_args__ = (
        Index("ix_evomind_rule_lookup", "cell_id", "name", "status"),
    )

    rule_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    conflict_group: Mapped[str] = mapped_column(String(80), default="")
    environment: Mapped[str] = mapped_column(String(48), default="any")
    priority: Mapped[int] = mapped_column(Integer, default=50)
    conditions_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    exceptions_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    then_action_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    else_action_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    depends_on_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    authorized: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(24), default="candidate", index=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    source_id: Mapped[str] = mapped_column(String(160), default="api")
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvoAssuranceRun(Base):
    """Independent Continuous Intelligence Assurance (CIA) evaluation snapshots."""
    __tablename__ = "evomind_assurance_runs"

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    cell_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    verdict: Mapped[str] = mapped_column(String(24), default="healthy", index=True)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    summary_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


_SCHEMA_READY = False
_VERIFIED_BINDS: dict[str, bool] = {}


def has_pgvector(bind: Any = None) -> bool:
    eng = admin_engine if bind is None or bind is default_engine else bind
    if getattr(eng, "dialect", None) is None or eng.dialect.name != "postgresql":
        return False
    try:
        with eng.connect() as conn:
            row = conn.execute(text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")).fetchone()
            return row is not None
    except Exception:
        return False


def pgvector_installed(bind: Any = None) -> bool:
    eng = admin_engine if bind is None or bind is default_engine else bind
    if getattr(eng, "dialect", None) is None or eng.dialect.name != "postgresql":
        return False
    try:
        with eng.connect() as conn:
            row = conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).fetchone()
            return row is not None
    except Exception:
        return False


def ensure_schema(bind: Any = None, *, enable_pgvector: bool = True) -> dict[str, Any]:
    """Create EvoMind tables & additive columns idempotently once per process (zero hot-path DDL locks)."""
    global _SCHEMA_READY
    eng = admin_engine if bind is None or bind is default_engine else bind
    dialect = getattr(eng.dialect, "name", "unknown") if getattr(eng, "dialect", None) is not None else "unknown"
    url_str = str(getattr(eng, "url", "") or "")
    cacheable = dialect == "postgresql" or (dialect == "sqlite" and ":memory:" not in url_str)
    bind_key = f"{dialect}:{url_str}:{id(eng)}"
    if cacheable and bind_key in _VERIFIED_BINDS and (bind is not None or _SCHEMA_READY):
        return {"ok": True, "dialect": dialect, "pgvector": _VERIFIED_BINDS[bind_key]}
    pgvec = False
    if enable_pgvector and dialect == "postgresql":
        if has_pgvector(eng):
            try:
                with eng.begin() as conn:
                    conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                pgvec = True
            except Exception:
                pgvec = pgvector_installed(eng)
    Base.metadata.create_all(
        bind=eng,
        tables=[
            EvoEntity.__table__,
            EvoEvidence.__table__,
            EvoAssertion.__table__,
            EvoVector.__table__,
            EvoDecisionPatch.__table__,
            EvoOutcome.__table__,
            EvoOutboxEvent.__table__,
            EvoEdge.__table__,
            EvoNamespace.__table__,
            EvoNamespacePermission.__table__,
            EvoContradiction.__table__,
            EvoRule.__table__,
            EvoAssuranceRun.__table__,
            EvoCatalogue.__table__,
            EvoLifecycle.__table__,
        ],
    )
    if dialect == "postgresql":
        with eng.begin() as conn:
            existing_cols = {
                r[0] for r in conn.execute(text(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name='evomind_assertions'"
                )).fetchall()
            }
            col_ddl = {
                "agent_id": "ALTER TABLE evomind_assertions ADD COLUMN agent_id VARCHAR(64)",
                "task_id": "ALTER TABLE evomind_assertions ADD COLUMN task_id VARCHAR(64)",
                "namespace": "ALTER TABLE evomind_assertions ADD COLUMN namespace VARCHAR(120) DEFAULT 'general'",
                "kind": "ALTER TABLE evomind_assertions ADD COLUMN kind VARCHAR(64) DEFAULT 'assertion'",
                "memory_tier": "ALTER TABLE evomind_assertions ADD COLUMN memory_tier VARCHAR(24) DEFAULT 'wem'",
                "metadata_json": "ALTER TABLE evomind_assertions ADD COLUMN metadata_json JSONB DEFAULT '{}'::jsonb",
                "domain": "ALTER TABLE evomind_assertions ADD COLUMN domain VARCHAR(16)",
                "memory": "ALTER TABLE evomind_assertions ADD COLUMN memory JSON DEFAULT '[]'",
                "cognitive_type": "ALTER TABLE evomind_assertions ADD COLUMN cognitive_type VARCHAR(16)",
                "origin": "ALTER TABLE evomind_assertions ADD COLUMN origin VARCHAR(16)",
                "told_by": "ALTER TABLE evomind_assertions ADD COLUMN told_by VARCHAR(160) NOT NULL DEFAULT ''",
                "privacy": "ALTER TABLE evomind_assertions ADD COLUMN privacy VARCHAR(20) NOT NULL DEFAULT 'internal'",
                "shared_with": "ALTER TABLE evomind_assertions ADD COLUMN shared_with JSON DEFAULT '[]'",
                "last_used": "ALTER TABLE evomind_assertions ADD COLUMN last_used TIMESTAMP WITH TIME ZONE",
                "helped": "ALTER TABLE evomind_assertions ADD COLUMN helped INTEGER NOT NULL DEFAULT 0",
                "hurt": "ALTER TABLE evomind_assertions ADD COLUMN hurt INTEGER NOT NULL DEFAULT 0",
            }
            added = False
            for col, ddl in col_ddl.items():
                if col not in existing_cols:
                    conn.execute(text(ddl))
                    added = True
            if conn.execute(text("SELECT data_type FROM information_schema.columns WHERE table_schema='public' AND table_name='evomind_entities' AND column_name='canonical_name'")).scalar() != "text":
                conn.execute(text("ALTER TABLE evomind_entities ALTER COLUMN canonical_name TYPE TEXT"))      # a locked name is longer
            if added:
                for idx_ddl in (
                    "CREATE INDEX IF NOT EXISTS ix_evomind_assertions_agent_id ON evomind_assertions (agent_id)",
                    "CREATE INDEX IF NOT EXISTS ix_evomind_assertions_task_id ON evomind_assertions (task_id)",
                    "CREATE INDEX IF NOT EXISTS ix_evomind_assertions_namespace ON evomind_assertions (namespace)",
                    "CREATE INDEX IF NOT EXISTS ix_evomind_assertions_kind ON evomind_assertions (kind)",
                    "CREATE INDEX IF NOT EXISTS ix_evomind_assertions_memory_tier ON evomind_assertions (memory_tier)",
                    "CREATE INDEX IF NOT EXISTS ix_evomind_assertions_domain ON evomind_assertions (domain)",
                    "CREATE INDEX IF NOT EXISTS ix_evomind_assertions_privacy ON evomind_assertions (privacy)",
                ):
                    conn.execute(text(idx_ddl))
    if cacheable:
        _VERIFIED_BINDS[bind_key] = pgvec
    if bind is None:
        _SCHEMA_READY = True
    return {"ok": True, "dialect": dialect, "pgvector": pgvec}


def emit_event(db: Session, event: EvoEvent) -> str:  # noqa: F811 - the event of EvoMind, not of SQLAlchemy
    """Idempotent outbox write inside the caller's DB transaction."""
    existing = db.get(EvoOutboxEvent, event.event_id)
    if existing is not None:
        return existing.event_id
    row = EvoOutboxEvent(
        event_id=event.event_id,
        event_type=event.event_type,
        schema_version=event.schema_version,
        cell_id=event.cell_id,
        scope=event.scope,
        taint=event.taint,
        agent_id=event.agent_id,
        task_id=event.task_id,
        correlation_id=event.correlation_id,
        causation_id=event.causation_id,
        refs_json=event.refs,
        payload_json=event.payload,
        occurred_at=event.occurred_at,
    )
    db.add(row)
    db.flush()
    return row.event_id


def cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def embed_text(text_val: str) -> list[float] | None:
    """Reuse Agentoodle's live embedding model (`local-embeddings` / configured role); fail softly to None."""
    clean = str(text_val or "").strip()
    if not clean:
        return None
    try:
        from agentoodle.llm import embeddings

        vecs = embeddings.question(clean[:1500])
        return vecs[0] if vecs and vecs[0] else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Cold Object Store (Local disk now; MinIO/S3 drop-in ready via MINIO_ENDPOINT)
# ---------------------------------------------------------------------------
class LocalObjectStore:
    """Content-addressed cold storage for raw traces, archived memories, and eval replays."""

    def __init__(self, root: Path | None = None) -> None:
        base = root or Path(os.environ.get("EVOMIND_OBJECT_DIR") or "data/evomind/cold")
        self.root = base

    def _safe_path(self, key: str) -> Path:
        clean = str(key or "").replace("\\", "/").lstrip("/")
        if ".." in Path(clean).parts or not clean:
            raise ValueError(f"Invalid object store key: {key!r}")
        return (self.root / clean).resolve()

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        target = self._safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
        return f"local://{key.lstrip('/')}"

    def put_json(self, key: str, payload: Any) -> str:
        return self.put_bytes(key, json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"), "application/json")

    def get_bytes(self, key: str) -> bytes | None:
        target = self._safe_path(key)
        return target.read_bytes() if target.is_file() else None

    def exists(self, key: str) -> bool:
        return self._safe_path(key).is_file()
