"""Overseer tables (main database). The Owner vault lives in a SEPARATE database: see overseer/vault/models.py."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, Float, Index, Integer, JSON, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, validates

from agentoodle.db import Base
from agentoodle.models import _utcnow


class OverseerEvent(Base):
    """Shared event format for every source: agent, osquery, wazuh, activitywatch, gdelt, bluesky, rss, overseer.

    `stream` decides where the Live Intelligence page shows it:
    observation | thinking | decision | communication | action | escalation."""

    __tablename__ = "overseer_events"
    __table_args__ = (
        Index("ix_overseer_events_ts", "ts"),
        Index("ix_overseer_events_stream_ts", "stream", "ts"),
        Index("ix_overseer_events_dedupe", "dedupe_key"),
        Index("ix_overseer_events_corr", "correlation_id"),
    )

    seq: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), default=uuid.uuid4, unique=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    source: Mapped[str] = mapped_column(String(40))
    kind: Mapped[str] = mapped_column(String(80), index=True)
    stream: Mapped[str] = mapped_column(String(20), default="observation")
    actor: Mapped[str] = mapped_column(String(120), default="")          # "Computer Observer", "Overseer", "Agent-03 → Overseer"
    subject_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    subject_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    severity: Mapped[int] = mapped_column(Integer, default=1)            # 0-5
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    dedupe_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    privacy: Mapped[str] = mapped_column(String(12), default="normal")   # normal | sensitive
    handled: Mapped[bool] = mapped_column(Boolean, default=False)       # detectors already looked at it


class OverseerCursor(Base):
    """Where each adapter stopped reading a source table (agent events, activity events)."""

    __tablename__ = "overseer_cursors"
    name: Mapped[str] = mapped_column(String(60), primary_key=True)
    position: Mapped[str] = mapped_column(String(120), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class OverseerDecision(Base):
    __tablename__ = "overseer_decisions"
    __table_args__ = (Index("ix_overseer_decisions_created", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    trigger: Mapped[str] = mapped_column(String(80))                     # detector name or "heartbeat" / "chat"
    playbook: Mapped[str | None] = mapped_column(String(80), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(64), index=True)
    situation: Mapped[str] = mapped_column(Text, default="")
    options: Mapped[list[Any]] = mapped_column(JSON, default=list)       # what the model wrote; read it with `considered`
    chosen: Mapped[str] = mapped_column(Text, default="")
    justification: Mapped[str] = mapped_column(Text, default="")
    devils_advocate: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    expected_result: Mapped[str] = mapped_column(Text, default="")
    event_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)   # worked | failed | overturned | unknown
    outcome_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)

    @validates("options")
    def _as_list(self, _key: str, value: Any) -> list[Any]:
        """A model that writes its options as one sentence has given one option, not a broken record."""
        return value if isinstance(value, list) else [value] if value else []

    @property
    def considered(self) -> list[Any]:
        return self._as_list("options", self.options)


class OverseerProposal(Base):
    """An action the Brain wants. Only the Guardian can turn it into a signed verdict."""

    __tablename__ = "overseer_proposals"
    __table_args__ = (Index("ix_overseer_proposals_status_created", "status", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    decision_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    proposer: Mapped[str] = mapped_column(String(120), default="overseer")   # overseer | agent:<id> | owner
    action: Mapped[str] = mapped_column(String(60))
    target: Mapped[str] = mapped_column(String(300), default="")
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    action_hash: Mapped[str] = mapped_column(String(64), index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    devils_advocate: Mapped[str | None] = mapped_column(Text, nullable=True)
    # proposed | allowed | denied | awaiting_approval | approved | rejected | expired | executed | failed
    status: Mapped[str] = mapped_column(String(24), default="proposed", index=True)
    permission_class: Mapped[str | None] = mapped_column(String(2), nullable=True)   # A | B | C | D
    risk: Mapped[str | None] = mapped_column(String(10), nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class GuardianVerdict(Base):
    __tablename__ = "guardian_verdicts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    proposal_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    action_hash: Mapped[str] = mapped_column(String(64))
    verdict: Mapped[str] = mapped_column(String(12))                    # ALLOW | DENY | APPROVAL
    permission_class: Mapped[str] = mapped_column(String(2))
    risk: Mapped[str] = mapped_column(String(10))
    reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    signature: Mapped[str | None] = mapped_column(String(128), nullable=True)
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    policy_version: Mapped[str] = mapped_column(String(64), default="")


class OwnerApproval(Base):
    """One owner approval for ONE exact action (hash of action + target + content). Single use, short expiry."""

    __tablename__ = "overseer_approvals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    proposal_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    action_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12), default="pending")   # pending | approved | rejected | expired | used
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)   # owner session that signed it
    signature: Mapped[str | None] = mapped_column(String(128), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class OverseerPolicy(Base):
    """Versioned owner policy: permission table overrides, budgets, allow-lists, autonomy mode.
    Writable only through the owner-signed Control Center endpoints (guardian role in production)."""

    __tablename__ = "overseer_policies"

    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    body: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    author: Mapped[str] = mapped_column(String(60), default="owner")
    note: Mapped[str] = mapped_column(Text, default="")
    signature: Mapped[str] = mapped_column(String(128), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class KillSwitch(Base):
    __tablename__ = "overseer_kill_switch"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    engaged: Mapped[bool] = mapped_column(Boolean, default=False)
    engaged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    engaged_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentTrust(Base):
    __tablename__ = "overseer_agent_trust"

    subject: Mapped[str] = mapped_column(String(120), primary_key=True)   # agent id, or "overseer"
    name: Mapped[str] = mapped_column(String(160), default="")
    trust: Mapped[float] = mapped_column(Float, default=0.5)
    state: Mapped[str] = mapped_column(String(16), default="active")      # active | suspended | probation
    probation_remaining: Mapped[int] = mapped_column(Integer, default=0)
    successes: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    violations: Mapped[int] = mapped_column(Integer, default=0)
    history: Mapped[list[Any]] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class WatchTopic(Base):
    __tablename__ = "overseer_watch_topics"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    topic: Mapped[str] = mapped_column(String(200))
    keywords: Mapped[list[str]] = mapped_column(JSON, default=list)
    project: Mapped[str | None] = mapped_column(String(200), nullable=True)
    sources: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["gdelt", "rss", "bluesky", "github"])
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class WorldItem(Base):
    __tablename__ = "overseer_world_items"
    __table_args__ = (Index("ix_overseer_world_items_seen", "seen_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    source: Mapped[str] = mapped_column(String(20))
    url: Mapped[str] = mapped_column(String(1000), unique=True)
    title: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    published: Mapped[str | None] = mapped_column(String(40), nullable=True)
    topic_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    relevance: Mapped[float] = mapped_column(Float, default=0.0)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class SensorStatus(Base):
    __tablename__ = "overseer_sensor_status"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    healthy: Mapped[bool] = mapped_column(Boolean, default=False)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class OverseerBriefing(Base):
    __tablename__ = "overseer_briefings"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    kind: Mapped[str] = mapped_column(String(16), default="morning")      # morning | nightly | adhoc
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    text: Mapped[str] = mapped_column(Text, default="")
    facts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class OverseerMessage(Base):
    """Overseer chat (owner ⇄ Overseer) and Overseer-initiated threads. Separate from Orchestrator chat sessions."""

    __tablename__ = "overseer_messages"
    __table_args__ = (Index("ix_overseer_messages_thread", "thread", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    thread: Mapped[str] = mapped_column(String(64), default="main")
    role: Mapped[str] = mapped_column(String(12))                        # owner | overseer
    text: Mapped[str] = mapped_column(Text)
    initiated: Mapped[bool] = mapped_column(Boolean, default=False)      # Overseer started this thread
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    refs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)     # decision ids, proposal ids, memories used


class OverseerAudit(Base):
    """Append-only, hash-chained audit trail: row_hash = sha256(prev_hash + canonical(row))."""

    __tablename__ = "overseer_audit"

    seq: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80))
    target: Mapped[str] = mapped_column(String(300), default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    row_hash: Mapped[str] = mapped_column(String(64))


class OwnerSession(Base):
    __tablename__ = "overseer_owner_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class OverseerProcedure(Base):
    """Procedural memory: how a KIND of task was solved (the tool steps that worked), reused as a hint next time.
    Built from the platform's own job records; holds no owner-vault data."""
    __tablename__ = "overseer_procedures"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(80), index=True)              # task kind (intent)
    signature: Mapped[str] = mapped_column(String(64), index=True)         # hash of kind + step shape
    goal: Mapped[str] = mapped_column(Text)                                # an example request it solved
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)   # [{tool, args (keys only), ok}]
    pitfalls: Mapped[list[str]] = mapped_column(JSON, default=list)        # tool calls that failed on the way
    successes: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    uses: Mapped[int] = mapped_column(Integer, default=0)                  # times offered as a hint
    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    task_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Learning loop: candidate -> trusted (proven) -> retired (stopped working). Only candidate/trusted are offered.
    status: Mapped[str] = mapped_column(String(16), default="candidate", server_default="candidate")
    hinted: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)  # task ids it was offered to, not yet judged
    helped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # offered, and the job then succeeded
    hurt: Mapped[int] = mapped_column(Integer, default=0, server_default="0")    # offered, and the job then failed
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class OverseerOutcomeStat(Base):
    """What works for which kind of task: results per (task kind, approach), approach = agent / mode / tool."""
    __tablename__ = "overseer_outcome_stats"
    __table_args__ = (Index("ix_overseer_outcome_kind", "kind", "approach_type", "approach"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(80))
    approach_type: Mapped[str] = mapped_column(String(16))                 # agent | mode | tool
    approach: Mapped[str] = mapped_column(String(160))
    runs: Mapped[int] = mapped_column(Integer, default=0)
    succeeded: Mapped[int] = mapped_column(Integer, default=0)
    revisions: Mapped[int] = mapped_column(Integer, default=0)             # critic sent the answer back
    seconds: Mapped[float] = mapped_column(Float, default=0.0)             # total, for the average
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class OverseerPlan(Base):
    """A plan that runs over days: steps that wait for a time and/or a condition ("if no reply by Friday"), each step
    still going through the Guardian like any other action (class C steps need the owner's approval every time)."""
    __tablename__ = "overseer_plans"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    goal: Mapped[str] = mapped_column(Text)
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="active")      # active | done | cancelled
    created_by: Mapped[str] = mapped_column(String(40), default="owner")
    log: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)  # check-ins: what it checked, what it did
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
