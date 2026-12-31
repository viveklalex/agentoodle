"""Tables of the cognitive core: one episodic log, one world graph, and what the core learns about itself and you.

- Episode: append-only record of something that happened (the source of truth every other memory is built from).
- Entity / Fact: the world graph. Facts are bitemporal: valid_from/valid_to say WHEN IT WAS TRUE, recorded_at says
  when it was learned; a newer fact closes the old one instead of overwriting it.
- Goal: long-term objectives -> projects -> tasks with observable success criteria and a permission envelope.
- Suggestion / InterestStat: proactive interventions and how you responded to each kind (learned usefulness).
- Hypothesis / Judgement: reasoning records and calibration (was the system right, per domain).
- Skill: a procedure compiled into a deterministic, parameterised workflow.
- FileState: content-hash cache of the workspace watcher (each file version is processed once).
- Snapshot: copies taken before changing files, so autonomous actions can be undone.
- Autonomy: earned autonomy level per action class.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, Float, Index, Integer, JSON, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from agentoodle.db import Base
from agentoodle.timeutil import now as utcnow


class Episode(Base):
    __tablename__ = "cog_episodes"
    __table_args__ = (Index("ix_cog_episodes_status_ts", "status", "ts"), Index("ix_cog_episodes_kind_ts", "kind", "ts"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    source: Mapped[str] = mapped_column(String(40), index=True)        # workspace | chat | agent | world | owner | core
    kind: Mapped[str] = mapped_column(String(60))                       # file.changed, chat.message, job.finished, ...
    summary: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    entities: Mapped[list[str]] = mapped_column(JSON, default=list)     # entity ids it mentions
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    severity: Mapped[int] = mapped_column(Integer, default=1)          # 0..5 as reported by the sensor
    salience: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="new")    # new -> attended | filed -> consolidated
    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True, deferred=True)     # a thousand numbers: read only by who compares them


class Entity(Base):
    __tablename__ = "cog_entities"
    __table_args__ = (Index("ix_cog_entities_kind_key", "kind", "key", unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(40))          # person, project, file, symbol, topic, org, tool, goal, ...
    key: Mapped[str] = mapped_column(String(400))          # normalised identity within its kind (path, name, ...)
    name: Mapped[str] = mapped_column(String(400))
    attrs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list)
    merged_into: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    activation: Mapped[float] = mapped_column(Float, default=0.0)     # recency/frequency of use (decays)
    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True, deferred=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Fact(Base):
    __tablename__ = "cog_facts"
    __table_args__ = (Index("ix_cog_facts_subject_pred", "subject_id", "predicate"), Index("ix_cog_facts_object", "object_id"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    subject_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True))
    predicate: Mapped[str] = mapped_column(String(80))
    object_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)   # an entity, or ...
    value: Mapped[Any] = mapped_column(JSON, nullable=True)                                 # ... a literal value
    confidence: Mapped[float] = mapped_column(Float, default=0.8)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source: Mapped[str] = mapped_column(String(60), default="core")
    episode_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)


class Goal(Base):
    __tablename__ = "cog_goals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    level: Mapped[str] = mapped_column(String(16), default="task")       # objective | project | milestone | task
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    criteria: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)   # observable checks (see goals.py)
    envelope: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)         # what may be done without asking
    entity_ids: Mapped[list[str]] = mapped_column(JSON, default=list)            # what this goal is about
    status: Mapped[str] = mapped_column(String(16), default="active")            # active | done | paused | dropped
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    priority: Mapped[int] = mapped_column(Integer, default=3)                    # 1 (low) .. 5 (high)
    review_hours: Mapped[int] = mapped_column(Integer, default=24)
    last_review: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(40), default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Suggestion(Base):
    __tablename__ = "cog_suggestions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(60), index=True)
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    goal_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    episode_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    delivery: Mapped[str] = mapped_column(String(16), default="briefing")  # now | briefing | silent
    status: Mapped[str] = mapped_column(String(16), default="open")       # open | accepted | dismissed | expired
    dedupe_key: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class InterestStat(Base):
    """Beta posterior of 'the owner finds this kind of suggestion useful'."""
    __tablename__ = "cog_interest"

    kind: Mapped[str] = mapped_column(String(60), primary_key=True)
    accepted: Mapped[float] = mapped_column(Float, default=0.0)
    dismissed: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Hypothesis(Base):
    __tablename__ = "cog_hypotheses"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    question: Mapped[str] = mapped_column(Text)
    statement: Mapped[str] = mapped_column(Text)
    domain: Mapped[str] = mapped_column(String(60), default="general", index=True)
    prior: Mapped[float] = mapped_column(Float, default=0.5)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)   # {for: bool, weight, text, source}
    test: Mapped[str] = mapped_column(Text, default="")                          # the cheapest check that decides it
    status: Mapped[str] = mapped_column(String(16), default="open")              # open | supported | refuted | dropped
    group_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)      # its day came: it was held against what was learned since
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Judgement(Base):
    """One claim made with a confidence, settled later: the raw material of calibration and the self-model."""
    __tablename__ = "cog_judgements"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    domain: Mapped[str] = mapped_column(String(60), index=True)
    claim: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float)
    outcome: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    ref: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)   # e.g. task id, hypothesis id
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Skill(Base):
    __tablename__ = "cog_skills"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(80), index=True)         # task kind it solves
    source_procedure: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    params: Mapped[list[str]] = mapped_column(JSON, default=list)      # parameter names the caller fills in
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)   # {tool, args (with {param} slots), expect}
    example: Mapped[str] = mapped_column(Text, default="")
    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    runs: Mapped[int] = mapped_column(Integer, default=0)
    successes: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="active")   # active | retired
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FileState(Base):
    __tablename__ = "cog_file_states"

    path: Mapped[str] = mapped_column(String(1000), primary_key=True)
    root: Mapped[str] = mapped_column(String(1000), index=True)
    size: Mapped[int] = mapped_column(BigInteger, default=0)          # files over 2 GB exist
    mtime: Mapped[float] = mapped_column(Float, default=0.0)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    modality: Mapped[str] = mapped_column(String(20), default="other")
    summary: Mapped[str] = mapped_column(Text, default="")
    indexed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)


class Snapshot(Base):
    __tablename__ = "cog_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    path: Mapped[str] = mapped_column(String(1000), index=True)
    stored_at: Mapped[str | None] = mapped_column(String(1000), nullable=True)   # None: the file did not exist before
    reason: Mapped[str] = mapped_column(String(300), default="")
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    restored: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Undo(Base):
    """One change a job made to a file, and how it is taken back (cognition/undo.py)."""
    __tablename__ = "cog_undo"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), index=True)
    did: Mapped[str] = mapped_column(String(20))                              # made, changed, moved, deleted
    path: Mapped[str] = mapped_column(Text)
    how: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)           # {"call": …} for the computer's files tool, {"snapshot": id}, {"aside": path}, or {} when nothing was kept
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Autonomy(Base):
    __tablename__ = "cog_autonomy"

    action: Mapped[str] = mapped_column(String(80), primary_key=True)     # action class, e.g. suggest.code, file.write
    level: Mapped[int] = mapped_column(Integer, default=0)                # 0 suggest, 1 act after approval, 2 act + report, 3 silent
    ceiling: Mapped[int] = mapped_column(Integer, default=1)              # the owner's maximum for this class
    successes: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Cursor(Base):
    """Where each background process got to (consolidation, store sync, ...)."""
    __tablename__ = "cog_cursors"

    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    position: Mapped[str] = mapped_column(String(200), default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Investigation(Base):
    """A specialist the core created for a purpose: its objective, scope, place in the delegation tree, the
    Guardian's verdict on creating it, the job that runs it, progress, findings and how it ended."""
    __tablename__ = "cog_investigations"
    __table_args__ = (Index("ix_cog_inv_status", "status"), Index("ix_cog_inv_trigger", "trigger_key"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    depth: Mapped[int] = mapped_column(Integer, default=1)                 # overseer=0 -> specialist=1 -> child=2 ...
    specialty: Mapped[str] = mapped_column(String(80))                    # repository, code_review, research, ... or new
    title: Mapped[str] = mapped_column(String(300))
    objective: Mapped[str] = mapped_column(Text)
    responsibilities: Mapped[list[str]] = mapped_column(JSON, default=list)
    scope: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)     # project/path/entities it is about
    capability: Mapped[str] = mapped_column(String(12), default="read")   # read | change
    recurring: Mapped[str | None] = mapped_column(String(100), nullable=True)   # cron when it is a monitor workflow
    trigger_key: Mapped[str] = mapped_column(String(200), default="")     # what caused it (dedupe, loop prevention)
    created_by: Mapped[str] = mapped_column(String(60), default="core")   # core | model | investigation:<id> | owner
    status: Mapped[str] = mapped_column(String(24), default="proposed")
    # proposed | awaiting_approval | denied | running | done | failed | timeout | cancelled
    proposal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verdict: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    schedule_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    progress: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    outcome: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
