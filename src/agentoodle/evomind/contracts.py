"""EvoMind Phase 0 — Frozen typed contracts, bi-temporal metadata, taint, and storage protocols."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

Scope = Literal["agent_private", "owner_private", "org", "project", "collective", "public_world"]
TaintLevel = Literal["trusted", "internal", "external"]
BlastRadius = Literal["read_only", "reversible_write", "external_side_effect", "irreversible"]
RecordStatus = Literal["candidate", "shadow", "validated", "superseded", "rejected", "revoked", "expired", "rolled_back"]
VerifierKind = Literal["delta", "exit_code", "sql_assertion", "api_receipt", "human_approval", "eval_suite", "llm_self_report"]
AgentLifecycle = Literal["dormant", "listening", "active", "learning"]

# Only external/deterministic verifiers may count as promotion evidence (anti-autophagy defense).
EXTERNAL_VERIFIERS: frozenset[str] = frozenset({
    "delta", "exit_code", "sql_assertion", "api_receipt", "human_approval", "eval_suite",
})


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


class TemporalProvenance(BaseModel):
    """Bi-temporal + provenance metadata attached to every WEM/CDM/PLE record."""
    cell_id: str = "default"
    scope: Scope = "agent_private"
    taint: TaintLevel = "internal"
    source_id: str = "system"
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    version: int = Field(default=1, ge=1)
    status: RecordStatus = "candidate"
    created_at: datetime = Field(default_factory=utcnow)
    recorded_at: datetime = Field(default_factory=utcnow)
    valid_from: datetime = Field(default_factory=utcnow)
    valid_to: datetime | None = None


class IdentityContext(BaseModel):
    """Layer 1: multi-principal ownership (Owner != Principal != User != Org)."""
    agent_id: str
    agent_name: str = ""
    role: str = "assistant"
    owner_id: str = "owner"
    principal_id: str = "owner"
    user_id: str = "owner"
    org_id: str = "personal"
    cell_id: str = "default"
    lifecycle: AgentLifecycle = "active"
    capabilities: list[str] = Field(default_factory=list)
    allowed_scopes: list[Scope] = Field(default_factory=lambda: ["agent_private", "owner_private", "project", "collective", "public_world"])


class GoalSpec(BaseModel):
    """Layer 2: persistent Goal (distinct from Task and Action)."""
    goal_id: str = Field(default_factory=new_id)
    objective: str
    success_criteria: list[str] = Field(default_factory=list)
    boundaries: list[str] = Field(default_factory=list)
    priority: int = Field(default=50, ge=0, le=100)
    max_budget_usd: float = Field(default=0.0, ge=0.0)
    status: Literal["active", "paused", "completed", "cancelled"] = "active"


class EntityRecord(BaseModel):
    entity_id: str = Field(default_factory=new_id)
    cell_id: str = "default"
    scope: Scope = "owner_private"
    entity_type: str
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)


class EvidenceRecord(BaseModel):
    evidence_id: str = Field(default_factory=new_id)
    source_id: str
    source_kind: str = "tool"
    verifier: VerifierKind = "api_receipt"
    reliability: float = Field(default=0.7, ge=0.0, le=1.0)
    taint: TaintLevel = "internal"
    summary: str = ""
    artifact_ref: str = ""
    recorded_at: datetime = Field(default_factory=utcnow)


class AssertionRecord(TemporalProvenance):
    """WEM bi-temporal claim (never silently overwritten; superseded with valid_to)."""
    assertion_id: str = Field(default_factory=new_id)
    entity_id: str
    predicate: str
    value: Any
    evidence_ids: list[str] = Field(default_factory=list)
    superseded_by: str | None = None


class DecisionPatchRecord(TemporalProvenance):
    """CDM core unit: conditional, causal, expiry-aware intervention."""
    patch_id: str = Field(default_factory=new_id)
    scope_key: str = "scope:general"
    os_family: str = "any"
    situation: str
    baseline: str = ""
    intervention: str
    mechanism: str = ""
    preconditions: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    conflict_set: list[str] = Field(default_factory=list)
    blast_radius: BlastRadius = "reversible_write"
    baseline_success_rate: float = Field(default=0.5, ge=0.0, le=1.0)
    expected_improvement: float = Field(default=0.1, ge=-1.0, le=1.0)
    evidence_ids: list[str] = Field(default_factory=list)
    success_count: int = Field(default=0, ge=0)
    fail_count: int = Field(default=0, ge=0)
    drift_check_after_uses: int = Field(default=25, ge=1)
    expires_at: datetime | None = None
    eval_passed: bool = False


class OutcomeRecord(BaseModel):
    """PLE outcome: external verifier proof (not raw LLM opinion)."""
    outcome_id: str = Field(default_factory=new_id)
    cell_id: str = "default"
    patch_id: str | None = None
    scope_key: str = "scope:general"
    agent_id: str = ""
    task_id: str = ""
    succeeded: bool
    verifier: VerifierKind = "api_receipt"
    latency_ms: float = Field(default=0.0, ge=0.0)
    cost_usd: float = Field(default=0.0, ge=0.0)
    diagnosis: str = ""
    side_effects: list[str] = Field(default_factory=list)
    recorded_at: datetime = Field(default_factory=utcnow)


class EvoEvent(BaseModel):
    """Idempotent event backbone contract (outbox -> Redpanda/Kafka ready)."""
    event_id: str = Field(default_factory=new_id)
    event_type: str
    schema_version: str = "1.0"
    cell_id: str = "default"
    scope: Scope = "agent_private"
    taint: TaintLevel = "internal"
    agent_id: str = ""
    task_id: str = ""
    correlation_id: str = ""
    causation_id: str = ""
    refs: dict[str, Any] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime = Field(default_factory=utcnow)


class ContextBundle(BaseModel):
    """Layer 4 output: compiled, conflict-resolved, token-budgeted agent context."""
    identity: IdentityContext | None = None
    org_preferences: list[str] = Field(default_factory=list)
    world_assertions: list[dict[str, Any]] = Field(default_factory=list)
    decision_patches: list[dict[str, Any]] = Field(default_factory=list)
    active_rules: list[dict[str, Any]] = Field(default_factory=list)
    experience_items: list[str] = Field(default_factory=list)
    taint_warnings: list[str] = Field(default_factory=list)
    char_budget: int = 2400
    chars_used: int = 0
    assembly_ms: float = 0.0

    def to_prompt_block(self) -> str:
        sections: list[str] = []
        if self.world_assertions:
            lines = [f"- [{a.get('taint', 'internal')}] {a.get('entity')} · {a.get('predicate')} = {a.get('value')} (conf {int(round(float(a.get('confidence', 0.7)) * 100))}%)" for a in self.world_assertions]
            sections.append("[EvoMind WEM — active world state]\n" + "\n".join(lines))
        if self.decision_patches:
            lines = [f"- [{str(p.get('status', 'candidate')).upper()} · {int(round(float(p.get('reliability', 0.5)) * 100))}% · {p.get('blast_radius', 'reversible_write')}] {p.get('intervention')} (when: {p.get('situation')})" for p in self.decision_patches]
            sections.append("[EvoMind CDM — applicable decision patches]\n" + "\n".join(lines))
        if self.active_rules:
            lines = [f"- [RULE {r.get('name')} v{r.get('version', 1)}] {r.get('action', {}).get('guidance') or r.get('action', {}).get('action')}" for r in self.active_rules]
            sections.append("[EvoMind Rules — active conditional policies]\n" + "\n".join(lines))
        if self.experience_items:
            sections.append("[EvoMind Experience]\n" + "\n".join(f"- {x}" for x in self.experience_items))
        if self.taint_warnings:
            sections.append("[Taint Notice] " + "; ".join(self.taint_warnings))
        text = "\n\n".join(sections)
        return text[: self.char_budget] if self.char_budget and len(text) > self.char_budget else text


# ---------------------------------------------------------------------------
# Storage / Event / Object protocols (swap single-box -> Qdrant/Redpanda/MinIO with 0 cognitive changes)
# ---------------------------------------------------------------------------
@runtime_checkable
class ObjectStore(Protocol):
    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str: ...
    def get_bytes(self, key: str) -> bytes | None: ...
    def exists(self, key: str) -> bool: ...


@runtime_checkable
class EventBus(Protocol):
    def publish(self, event: EvoEvent) -> str: ...
    def list_unpublished(self, limit: int = 100) -> list[EvoEvent]: ...
    def mark_published(self, event_ids: list[str]) -> int: ...
