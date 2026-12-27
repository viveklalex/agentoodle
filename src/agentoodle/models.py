from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, JSON, LargeBinary, String, Text, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from agentoodle import bell, live  # noqa: F401 - every program that puts a job in line rings for it, and every step is told as it is written down
from agentoodle.db import Base
from agentoodle.timeutil import now as _utcnow


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), onupdate=func.now()
    )


class Agent(Base, TimestampMixin):
    __tablename__ = "agents"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    role: Mapped[str] = mapped_column(String(80), default="worker")
    description: Mapped[str] = mapped_column(Text, default="")
    lifecycle_type: Mapped[str] = mapped_column(String(32), default="persistent", index=True)
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)
    system_prompt: Mapped[str] = mapped_column(Text, default="You are a helpful specialist agent.")
    model_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    allowed_tools: Mapped[list[str]] = mapped_column(JSON, default=list)
    memory_policy: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    parent_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    delegation_depth_limit: Mapped[int] = mapped_column(Integer, default=2, nullable=False)

    parent: Mapped[Agent | None] = relationship(remote_side=[id], back_populates="children")
    children: Mapped[list[Agent]] = relationship(back_populates="parent")


class AgentInstance(Base):
    __tablename__ = "agent_instances"
    __table_args__ = (Index("ix_agent_instances_agent_task", "agent_id", "task_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"))
    task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    lifecycle_type: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(24), default="created", index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    context_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Task(Base, TimestampMixin):
    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_status_available", "status", "available_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    prompt: Mapped[str] = mapped_column(Text)
    execution_mode: Mapped[str] = mapped_column(String(24), default="loop")
    agent_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    retain_memory: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    # The whole of what a job made, often hundreds of thousands of characters: read when somebody asks for it, not with every list of jobs.
    # A list that shows results says so: select(Task).options(undefer(Task.result)).
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, deferred=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    locked_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agent_schedules.id", ondelete="SET NULL"), nullable=True
    )
    plan_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Who/what started this job: chat, workflow (ui/cli), api, mcp, schedule — plus ids for tracing.
    trigger_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class MemoryNode(Base):
    __tablename__ = "memory_nodes"
    __table_args__ = (
        Index("ix_memory_nodes_agent_type", "agent_id", "memory_type"),
        Index("ix_memory_nodes_scope_created", "scope", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    scope: Mapped[str] = mapped_column(String(16), default="private", index=True)  # private/shared
    namespace: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)  # integration memory, e.g. telegram_001
    memory_type: Mapped[str] = mapped_column(String(16), index=True)  # stm/wm/ltm/shared
    node_type: Mapped[str] = mapped_column(String(60), default="fact")
    label: Mapped[str] = mapped_column(String(240))
    content: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now(), index=True)


class MemoryVector(Base):
    """A memory's meaning as a vector (local embedding model), for meaning-based recall. Recomputed when the
    memory's text or the embedding model changes; removed with its memory."""
    __tablename__ = "memory_vectors"

    node_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("memory_nodes.id", ondelete="CASCADE"),
                                               primary_key=True)
    model: Mapped[str] = mapped_column(String(120))
    text_hash: Mapped[str] = mapped_column(String(40))
    vector: Mapped[list[float]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class MemoryEdge(Base):
    __tablename__ = "memory_edges"
    __table_args__ = (
        Index("ix_memory_edges_source", "source_node_id"),
        Index("ix_memory_edges_target", "target_node_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_node_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("memory_nodes.id", ondelete="CASCADE")
    )
    target_node_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("memory_nodes.id", ondelete="CASCADE")
    )
    relationship: Mapped[str] = mapped_column(String(100))
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class AgentSchedule(Base, TimestampMixin):
    __tablename__ = "agent_schedules"
    __table_args__ = (Index("ix_agent_schedules_enabled_due", "enabled", "next_run_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(140))
    cron_expression: Mapped[str] = mapped_column(String(100))
    timezone: Mapped[str] = mapped_column(String(80), default="UTC")
    prompt: Mapped[str] = mapped_column(Text)
    agent_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    execution_mode: Mapped[str] = mapped_column(String(24), default="loop")
    retain_memory: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    plan_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Event-driven jobs (jobs/service.py): {"kind": continuous|after|manual|schedule, ...}
    trigger_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_created", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_type: Mapped[str] = mapped_column(String(32), default="system")
    actor_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    action: Mapped[str] = mapped_column(String(120))
    resource_type: Mapped[str] = mapped_column(String(80))
    resource_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class ExecutionEvent(Base):
    """Durable workflow timeline and live dashboard event stream."""

    __tablename__ = "execution_events"
    __table_args__ = (
        Index("ix_execution_events_task_created", "task_id", "created_at"),
        Index("ix_execution_events_agent_created", "agent_id", "created_at"),
        Index("ix_execution_events_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(80), index=True)
    level: Mapped[str] = mapped_column(String(16), default="info")
    message: Mapped[str] = mapped_column(String(1000))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"
    __table_args__ = (
        Index("ix_approval_requests_task_status", "task_id", "status"),
        Index("ix_approval_requests_status_created", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    request_type: Mapped[str] = mapped_column(String(40), default="tool_access")
    resource_name: Mapped[str] = mapped_column(String(200))
    permission: Mapped[str] = mapped_column(String(40), default="execute")
    description: Mapped[str] = mapped_column(Text, default="")
    scope_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    requested_by: Mapped[str] = mapped_column(String(120), default="main agent")
    decided_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Human-in-the-loop requests are attached to one execution node and carry what the human reviews/edits.
    node_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    on_timeout: Mapped[str | None] = mapped_column(String(16), nullable=True)


class AgentPermission(Base):
    __tablename__ = "agent_permissions"
    __table_args__ = (
        Index("ix_agent_permissions_agent_resource", "agent_id", "resource_type", "resource_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    resource_type: Mapped[str] = mapped_column(String(40), default="tool")
    resource_name: Mapped[str] = mapped_column(String(200))
    permission: Mapped[str] = mapped_column(String(40), default="execute")
    status: Mapped[str] = mapped_column(String(24), default="active")
    granted_by: Mapped[str] = mapped_column(String(120), default="user")
    scope_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    # Delegation chain: a child's grant points at the parent grant it was carved from. Revoking a grant revokes
    # every grant delegated from it (access/service.py). None = granted directly by the owner or platform policy.
    parent_grant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[str | None] = mapped_column(String(120), nullable=True)


class AgentDelegation(Base):
    __tablename__ = "agent_delegations"
    __table_args__ = (
        Index("ix_agent_delegations_parent_task", "parent_agent_id", "task_id"),
        Index("ix_agent_delegations_child", "child_agent_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    parent_agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"))
    child_agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"))
    task_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"))
    depth: Mapped[int] = mapped_column(Integer, default=1)
    capabilities_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(24), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class DataSource(Base, TimestampMixin):
    """A user-configured, read-only data source used by generated AI Boards."""
    __tablename__ = "data_sources"
    __table_args__ = (Index("ix_data_sources_kind_status", "kind", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(160), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)  # mysql/postgresql/sqlite_file/rest
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)
    encrypted_connection: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    schema_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    created_by_task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )


class GeneratedApp(Base, TimestampMixin):
    """Persisted natural-language-generated dashboard/application specification."""
    __tablename__ = "generated_apps"
    __table_args__ = (Index("ix_generated_apps_status_updated", "status", "updated_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(180), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    prompt: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)
    app_spec: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    source_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    refresh_seconds: Mapped[int] = mapped_column(Integer, default=15)
    spec_version: Mapped[int] = mapped_column(Integer, default=1)
    last_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    created_by_task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )


class AppLineage(Base):
    """Lineage edges linking AI Boards to their data, agent and workflow origins."""
    __tablename__ = "app_lineage"
    __table_args__ = (Index("ix_app_lineage_app", "app_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    app_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("generated_apps.id", ondelete="CASCADE"), index=True
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("data_sources.id", ondelete="SET NULL"), nullable=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    relation_type: Mapped[str] = mapped_column(String(60))  # reads_from/created_by/derived_from
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class AppVersion(Base):
    """Previous generated application specifications for safe conversational edits."""
    __tablename__ = "app_versions"
    __table_args__ = (Index("ix_app_versions_app_created", "app_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    app_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("generated_apps.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    prompt: Mapped[str] = mapped_column(Text)
    app_spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class WorkspaceDataset(Base, TimestampMixin):
    """A small, user-created relational-style dataset stored in platform PostgreSQL.

    Rows are JSON objects so a user can ask for almost any lightweight tracker without
    requiring runtime DDL or a second database server.
    """
    __tablename__ = "workspace_datasets"
    __table_args__ = (Index("ix_workspace_datasets_status_updated", "status", "updated_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(160), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    schema_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)
    created_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    created_by_task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )


class WorkspaceRecord(Base, TimestampMixin):
    """One record inside a managed dataset; arbitrary fields are validated against dataset schema."""
    __tablename__ = "workspace_records"
    __table_args__ = (
        Index("ix_workspace_records_dataset_status", "dataset_id", "status"),
        Index("ix_workspace_records_dataset_updated", "dataset_id", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspace_datasets.id", ondelete="CASCADE"), index=True
    )
    data_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)


class ChatSession(Base, TimestampMixin):
    """A conversation with Agentoodle, like a chat thread."""

    __tablename__ = "chat_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(160), default="New chat")
    archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (Index("ix_chat_messages_session_created", "session_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # user / assistant
    content: Mapped[str] = mapped_column(Text, default="")
    # Structured result for the UI: kind (answer/workflow/board/...), task id, app, errors.
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())

    @classmethod
    def remembered(cls):
        """Not of a chat that was sent with retain_memory: false."""
        return cls.payload["not_remembered"].as_boolean().is_not(True)


class PluginInstall(Base, TimestampMixin):
    """An MCP server installed from the UI (catalog or custom), persisted for API and worker."""

    __tablename__ = "plugin_installs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(60), unique=True, index=True)  # MCP server key → tool prefix mcp__<name>__
    title: Mapped[str] = mapped_column(String(160), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(24), default="catalog")  # catalog / custom
    catalog_id: Mapped[str | None] = mapped_column(String(60), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # transport/command/args/url (no secrets)
    secret_env: Mapped[str | None] = mapped_column(Text, nullable=True)  # Fernet-encrypted JSON env, never returned
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    installed_by: Mapped[str] = mapped_column(String(120), default="user")


class Skill(Base, TimestampMixin):
    """Reusable instruction pack an agent can be granted; injected into that agent's system prompt."""

    __tablename__ = "skills"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(160), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    recommended_tools: Mapped[list[str]] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(24), default="custom")  # builtin / custom / imported
    created_by: Mapped[str] = mapped_column(String(120), default="user")


class ShownAddress(Base):
    """A web address a page or an outside service once showed (only its hash): following it later, in another job, is reading, not sending."""

    __tablename__ = "shown_addresses"

    address_hash: Mapped[str] = mapped_column(String(40), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)


class PlatformSetting(Base, TimestampMixin):
    """Runtime settings changed from the UI (e.g. the decision model); overrides .env defaults."""

    __tablename__ = "platform_settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ChatAttachment(Base):
    """A file uploaded in chat; stored in the agent workspace, profiled for the planner and agents."""

    __tablename__ = "chat_attachments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    filename: Mapped[str] = mapped_column(String(260))
    rel_path: Mapped[str] = mapped_column(String(500))  # relative to the workspace root agents use
    mime: Mapped[str] = mapped_column(String(120), default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    category: Mapped[str] = mapped_column(String(24), default="binary")  # structured / semi_structured / unstructured / binary
    file_type: Mapped[str] = mapped_column(String(24), default="")
    profile: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # schema, rows, columns, pages, preview…
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class CustomTool(Base, TimestampMixin):
    """A tool proposed by an agent (or written by the user): Python code that runs in the isolated sandbox.

    Lifecycle: pending_review → active (after a human approves the code) → disabled; or rejected.
    Agents still need a normal per-agent tool approval before they can call an active tool.
    """

    __tablename__ = "custom_tools"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(60), unique=True, index=True)  # public name: custom__<name>
    description: Mapped[str] = mapped_column(Text, default="")
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    code: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="pending_review", index=True)
    created_by: Mapped[str] = mapped_column(String(120), default="user")
    created_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=60)


# ---------------------------------------------------------------------------------------------
# Integration memory platform: connect an API/MCP application → store its data in PostgreSQL →
# let authorized agents use it. One namespace per connection (e.g. telegram_001).
# ---------------------------------------------------------------------------------------------
class IntegrationConnection(Base, TimestampMixin):
    __tablename__ = "integration_connections"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(40), index=True)            # telegram
    name: Mapped[str] = mapped_column(String(120))
    namespace: Mapped[str] = mapped_column(String(80), unique=True, index=True)  # telegram_001
    account: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)        # non-secret identity (bot username, id)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    mode: Mapped[str] = mapped_column(String(20), default="on_demand")         # on_demand | sync
    sync_interval_seconds: Mapped[int] = mapped_column(Integer, default=300)
    extract_knowledge: Mapped[bool] = mapped_column(Boolean, default=True)      # no longer a choice: every connected app's entries become knowledge
    status: Mapped[str] = mapped_column(String(24), default="connected", index=True)  # connected | error | paused | disconnected
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(120), default="user")


class IntegrationCredential(Base, TimestampMixin):
    """Secrets live apart from the connection row, Fernet-encrypted, and are never returned by the API."""

    __tablename__ = "integration_credentials"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    connection_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("integration_connections.id", ondelete="CASCADE"), unique=True)
    secret_enc: Mapped[str] = mapped_column(Text)
    fingerprint: Mapped[str] = mapped_column(String(24), default="")   # e.g. "…a1b2" for display
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IntegrationSyncState(Base, TimestampMixin):
    __tablename__ = "integration_sync_state"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    connection_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("integration_connections.id", ondelete="CASCADE"), unique=True)
    cursor: Mapped[str | None] = mapped_column(String(120), nullable=True)   # telegram: next update offset
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str] = mapped_column(String(24), default="never")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    items_synced: Mapped[int] = mapped_column(Integer, default=0)
    runs: Mapped[int] = mapped_column(Integer, default=0)


class IntegrationItem(Base):
    __tablename__ = "integration_items"
    __table_args__ = (
        UniqueConstraint("connection_id", "external_id", name="uq_integration_items_external"),
        Index("ix_integration_items_ns_time", "namespace", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    connection_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("integration_connections.id", ondelete="CASCADE"), index=True)
    namespace: Mapped[str] = mapped_column(String(80), index=True)
    external_id: Mapped[str] = mapped_column(String(160))
    item_type: Mapped[str] = mapped_column(String(40), default="message")
    container_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)   # chat id
    container_name: Mapped[str | None] = mapped_column(String(240), nullable=True)
    author: Mapped[str | None] = mapped_column(String(240), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    direction: Mapped[str] = mapped_column(String(12), default="in")   # in | out
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class MemoryNamespace(Base, TimestampMixin):
    __tablename__ = "memory_namespaces"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(24), default="integration")
    connection_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("integration_connections.id", ondelete="SET NULL"), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)


class MemoryPermission(Base, TimestampMixin):
    __tablename__ = "memory_permissions"
    __table_args__ = (UniqueConstraint("namespace", "agent_id", "permission", name="uq_memory_permission"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    namespace: Mapped[str] = mapped_column(String(80), index=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    permission: Mapped[str] = mapped_column(String(16), default="read")   # read | write
    status: Mapped[str] = mapped_column(String(16), default="active")
    granted_by: Mapped[str] = mapped_column(String(120), default="user")


class ActivityEvent(Base):
    """Every external API call, sync, extraction, search and send — the lineage of where integration data flows."""

    __tablename__ = "activity_events"
    __table_args__ = (Index("ix_activity_events_ns_created", "namespace", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("integration_connections.id", ondelete="CASCADE"), nullable=True, index=True)
    namespace: Mapped[str | None] = mapped_column(String(80), nullable=True)
    action: Mapped[str] = mapped_column(String(40), index=True)     # api_call | sync | extract | search | send | connect | permission
    target: Mapped[str] = mapped_column(String(240), default="")     # e.g. "api.telegram.org/getUpdates"
    status: Mapped[str] = mapped_column(String(16), default="ok")
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    actor_type: Mapped[str] = mapped_column(String(24), default="system")   # system | user | agent | worker
    actor: Mapped[str | None] = mapped_column(String(160), nullable=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True, index=True)
    trace_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now(), index=True)


class AgentWorkingState(Base):
    """The talk and the results of an agent in the middle of its step (orchestration/working_state.py)."""

    __tablename__ = "agent_working_states"

    task_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    step: Mapped[str] = mapped_column(String(40), primary_key=True)
    state: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now(), onupdate=func.now())


class AgentMessage(Base):
    """What one agent of a job writes to another (communication/mail.py)."""

    __tablename__ = "agent_messages"
    __table_args__ = (Index("ix_agent_messages_inbox", "task_id", "recipient_agent_id", "read_at"), Index("ix_agent_messages_sent", "task_id", "sender_agent_id"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"))
    sender_agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"))
    sender_step: Mapped[str] = mapped_column(Text, default="")            # which run of it: an agent may run once per item
    recipient_agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"))
    recipient_step: Mapped[str] = mapped_column(Text, default="")         # "" = whichever run looks first
    text: Mapped[str] = mapped_column(Text)
    question: Mapped[bool] = mapped_column(Boolean, default=False)
    reply_to: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ExecutionCheckpoint(Base):
    """Per-agent execution state of a job (Checkpoint Manager). Lets an interrupted or partly failed job resume
    without re-running agents that already succeeded, and lets a person cancel one agent and its dependents."""

    __tablename__ = "execution_checkpoints"
    __table_args__ = (UniqueConstraint("task_id", "node_key", name="uq_execution_checkpoint_node"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    node_key: Mapped[str] = mapped_column(String(80))
    agent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    # pending | waiting | running | retrying | succeeded | failed | timed_out | blocked | skipped | cancelled
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_class: Mapped[str | None] = mapped_column(String(24), nullable=True)   # recoverable | fatal | timeout | cancelled | dependency
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)              # why waiting / blocked / skipped
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now(), onupdate=func.now())


class WorkflowTemplate(Base, TimestampMixin):
    """A saved, reusable workflow: either hand-designed agents (definition) or an objective the planner turns into
    agents at run time ("let agents decide"). Runs, schedules and the main agent all start jobs from it."""
    __tablename__ = "workflow_templates"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(140), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(16), default="designed")  # designed | auto
    objective: Mapped[str] = mapped_column(Text, default="")
    definition: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    layout: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # builder node positions
    cron_expression: Mapped[str | None] = mapped_column(String(100), nullable=True)
    timezone: Mapped[str] = mapped_column(String(80), default="UTC")
    schedule_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    approved_tools: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # agent key -> tools approved before
    auto_approve_known_tools: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(24), default="active")
    created_by: Mapped[str] = mapped_column(String(120), default="user")
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)


# --------------------------------------------------------------------------- Human-in-the-loop + output evaluation
class AgentHitlConfig(Base, TimestampMixin):
    """Per-agent Human-in-the-Loop policy, read by the shared HITL controller."""
    __tablename__ = "agent_hitl_config"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), unique=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    tool_policies: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)   # tool name -> "always" | "never"
    after_evaluation: Mapped[bool] = mapped_column(Boolean, default=True)       # evaluation can ask a human
    before_final: Mapped[bool] = mapped_column(Boolean, default=False)          # every final output needs sign-off
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=1800)
    on_timeout: Mapped[str] = mapped_column(String(16), default="reject")       # reject | approve | fail
    allow_modify: Mapped[bool] = mapped_column(Boolean, default=True)
    instructions: Mapped[str] = mapped_column(Text, default="")                 # shown to the reviewer


class AgentOutputConfig(Base, TimestampMixin):
    """Per-agent Output Evaluation policy, read by the shared evaluation engine."""
    __tablename__ = "agent_output_config"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), unique=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    output_format: Mapped[str] = mapped_column(String(16), default="text")      # text | json
    schema_rule_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)  # reusable schema
    inline_schema: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    quality: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    on_fail: Mapped[str] = mapped_column(String(24), default="request_approval")  # request_approval | retry | fail | flag
    min_score: Mapped[float] = mapped_column(Float, default=0.0)


class EvaluationRule(Base, TimestampMixin):
    """Reusable schema or business rule that several agents can share."""
    __tablename__ = "evaluation_rules"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(140), unique=True)
    kind: Mapped[str] = mapped_column(String(24), default="business_rule")    # schema | business_rule
    description: Mapped[str] = mapped_column(Text, default="")
    definition: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(120), default="user")


class AgentEvaluationRule(Base):
    """Business rules attached to one agent: a reusable rule (rule_id) or an inline one (definition)."""
    __tablename__ = "agent_evaluation_rules"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    rule_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("evaluation_rules.id", ondelete="CASCADE"), nullable=True)
    definition: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class ApprovalHistory(Base):
    """Append-only trail of every action on an approval request (requested, approved, modified, timed out…)."""
    __tablename__ = "approval_history"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    request_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("approval_requests.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(24))
    actor: Mapped[str] = mapped_column(String(120), default="system")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class OutputEvaluation(Base):
    """One evaluation of one agent output in one execution."""
    __tablename__ = "output_evaluations"
    __table_args__ = (Index("ix_output_evaluations_task", "task_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"))
    agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    node_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    passed: Mapped[bool] = mapped_column(Boolean, default=True)
    score: Mapped[float] = mapped_column(Float, default=1.0)
    action: Mapped[str] = mapped_column(String(24), default="pass")          # pass | flag | require_approval | retry | fail
    checks: Mapped[list[Any]] = mapped_column(JSON, default=list)
    output_preview: Mapped[str] = mapped_column(Text, default="")
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


# --------------------------------------------------------------------------- Knowledge & query engine
# The graph holds metadata and ontology only (sources, datasets/documents, concepts, mappings, relationships,
# retrieval pointers). Table data lives in DuckDB; document text lives in the separate retrieval index.
class KnowledgeSource(Base, TimestampMixin):
    __tablename__ = "kg_sources"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(140), unique=True)
    kind: Mapped[str] = mapped_column(String(32), default="local_folder")  # connector type
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)     # e.g. {"path": "..."}
    status: Mapped[str] = mapped_column(String(24), default="new")         # new | scanning | ready | error
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_scan_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class KnowledgeDataset(Base, TimestampMixin):
    __tablename__ = "kg_datasets"
    __table_args__ = (UniqueConstraint("source_id", "path", "sheet", name="uq_kg_dataset_path"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("kg_sources.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="table")          # table | document
    name: Mapped[str] = mapped_column(String(160))                          # SQL table name / document title
    path: Mapped[str] = mapped_column(Text)
    sheet: Mapped[str] = mapped_column(String(120), default="")
    format: Mapped[str] = mapped_column(String(16), default="csv")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    fingerprint: Mapped[str] = mapped_column(String(64), default="")
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    columns: Mapped[list[Any]] = mapped_column(JSON, default=list)          # profile per column
    summary: Mapped[str] = mapped_column(Text, default="")
    entity: Mapped[str | None] = mapped_column(String(120), nullable=True)  # ontology entity it describes
    # User edits that survive rescans: description, tags, entity override, extra / hidden joins.
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="ready")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class OntologyConcept(Base, TimestampMixin):
    __tablename__ = "kg_concepts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(140), unique=True)
    kind: Mapped[str] = mapped_column(String(24), default="attribute")      # entity | measure | dimension | time | identifier | attribute
    description: Mapped[str] = mapped_column(Text, default="")
    synonyms: Mapped[list[str]] = mapped_column(JSON, default=list)
    origin: Mapped[str] = mapped_column(String(16), default="auto")         # auto | user


class ConceptMapping(Base):
    """Source mapping: which dataset column (or whole dataset) expresses a concept."""
    __tablename__ = "kg_mappings"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    concept_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("kg_concepts.id", ondelete="CASCADE"), index=True)
    dataset_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("kg_datasets.id", ondelete="CASCADE"), index=True)
    column: Mapped[str] = mapped_column(String(160), default="")            # "" = the dataset itself
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    method: Mapped[str] = mapped_column(String(32), default="name")


class DatasetRelationship(Base):
    """Join path between two tables, inferred from names and verified on the values."""
    __tablename__ = "kg_relationships"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    left_dataset_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("kg_datasets.id", ondelete="CASCADE"), index=True)
    left_column: Mapped[str] = mapped_column(String(160))
    right_dataset_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("kg_datasets.id", ondelete="CASCADE"), index=True)
    right_column: Mapped[str] = mapped_column(String(160))
    overlap: Mapped[float] = mapped_column(Float, default=0.0)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)


class RetrievalChunk(Base):
    """Retrieval index (separate from the graph): document text chunks with a pointer back to the source."""
    __tablename__ = "kg_chunks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dataset_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("kg_datasets.id", ondelete="CASCADE"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    pointer: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)     # {"path", "line_start", "line_end"}
    terms: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)       # term -> frequency (BM25)


class TextVector(Base):
    """What the description of a tool means, as numbers (tools/semantic.py): made once, so that a restart does not make thousands of them again."""
    __tablename__ = "text_vectors"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    model: Mapped[str] = mapped_column(String(200))
    vector: Mapped[bytes] = mapped_column(LargeBinary)


class KnownStep(Base):
    """A first step the agent knows by heart for a request in these words (core/known.py)."""
    __tablename__ = "known_steps"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    words: Mapped[str] = mapped_column(Text)
    calls: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    why: Mapped[str] = mapped_column(Text, default="")
    used: Mapped[int] = mapped_column(Integer, default=0)
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    answers: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)      # what was said when exactly this came back


class KnowledgeQuery(Base):
    """One question answered by the query engine, with its plan, SQL and evidence."""
    __tablename__ = "kg_queries"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    question: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="answered")
    plan: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    answer: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    asked_by: Mapped[str] = mapped_column(String(120), default="user")
    task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
