from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentoodle.whereabouts import zone


LifecycleType = Literal[
    "permanent", "persistent", "session", "task", "ephemeral", "scheduled", "event_driven"
]
MemoryType = Literal["stm", "wm", "ltm", "shared"]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class AgentCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    role: str = Field(default="worker", max_length=80)
    description: str = ""
    lifecycle_type: LifecycleType = "persistent"
    system_prompt: str = "You are a helpful specialist agent."
    model_name: str | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    memory_policy: dict[str, Any] = Field(default_factory=dict)
    parent_agent_id: uuid.UUID | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Agent name cannot be blank")
        return value


class AgentRead(ORMModel):
    id: uuid.UUID
    name: str
    role: str
    description: str
    lifecycle_type: str
    status: str
    system_prompt: str
    model_name: str | None
    allowed_tools: list[str]
    memory_policy: dict[str, Any]
    parent_agent_id: uuid.UUID | None
    is_system: bool = False
    created_at: datetime
    kinds: list[str] = Field(default_factory=list)          # Persistent, Recurring, Stateless … (core/agents.py)


class PromptPlanCreate(BaseModel):
    prompt: str = Field(min_length=1, max_length=20000)
    timezone: str = Field(default_factory=zone)
    run_now: bool | None = None
    retain_memory: bool = True


class ApprovalDecision(BaseModel):
    actor: str = Field(default="local-user", min_length=1, max_length=120)
    reason: str | None = Field(default=None, max_length=1000)


class TaskCreate(BaseModel):
    prompt: str = Field(min_length=1, max_length=20000)
    agent_ids: list[uuid.UUID] = Field(default_factory=list)
    retain_memory: bool = False
    max_attempts: int = Field(default=3, ge=1, le=10)


class TaskRead(ORMModel):
    id: uuid.UUID
    prompt: str
    execution_mode: str
    agent_ids: list[str]
    retain_memory: bool
    status: str
    result: dict[str, Any] | None
    error: str | None
    attempts: int
    max_attempts: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    plan_json: dict[str, Any] | None = None


class MemoryNodeCreate(BaseModel):
    memory_type: MemoryType
    label: str = Field(min_length=1, max_length=240)
    content: dict[str, Any] = Field(default_factory=dict)
    node_type: str = "fact"
    confidence: float = Field(default=1.0, ge=0, le=1)
    task_id: uuid.UUID | None = None
    expires_at: datetime | None = None


class MemoryNodeRead(ORMModel):
    id: uuid.UUID
    agent_id: uuid.UUID | None
    task_id: uuid.UUID | None
    scope: str
    memory_type: str
    node_type: str
    label: str
    content: dict[str, Any]
    provenance: dict[str, Any]
    confidence: float
    expires_at: datetime | None
    created_at: datetime


class MemoryEdgeCreate(BaseModel):
    source_node_id: uuid.UUID
    target_node_id: uuid.UUID
    relationship: str = Field(min_length=1, max_length=100)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ScheduleCreate(BaseModel):
    name: str = Field(min_length=2, max_length=140)
    cron_expression: str = Field(min_length=9, max_length=100)
    timezone: str = "UTC"
    prompt: str = Field(min_length=1, max_length=20000)
    agent_ids: list[uuid.UUID] = Field(default_factory=list)
    retain_memory: bool = False


class ScheduleRead(ORMModel):
    id: uuid.UUID
    name: str
    cron_expression: str
    timezone: str
    prompt: str
    agent_ids: list[str]
    execution_mode: str
    retain_memory: bool
    enabled: bool
    next_run_at: datetime
    last_run_at: datetime | None


class ToolExecute(BaseModel):
    agent_id: uuid.UUID
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class DataSourceConnect(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    kind: Literal["mysql", "postgresql"]
    connection_url: str = Field(min_length=10, max_length=2000)


class RestSourceConnect(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    base_url: str = Field(min_length=8, max_length=1000)
    sample_path: str = Field(default="/", max_length=500)
    headers: dict[str, str] = Field(default_factory=dict)


class AppGenerate(BaseModel):
    prompt: str = Field(min_length=3, max_length=12000)
    source_ids: list[uuid.UUID] = Field(default_factory=list)
    created_by_agent_id: uuid.UUID | None = None
    created_by_task_id: uuid.UUID | None = None
    answered: dict[str, Any] | None = None      # the reply to a question about a word: {"question", "answer", "meaning"}


class AppUpdate(BaseModel):
    prompt: str = Field(min_length=3, max_length=12000)
    answered: dict[str, Any] | None = None


class AppRecordWrite(BaseModel):
    data: dict[str, Any] = Field(min_length=1)


class AppRefreshConfig(BaseModel):
    refresh_seconds: int = Field(ge=5, le=30)


class AppLineageCreate(BaseModel):
    source_id: uuid.UUID | None = None
    agent_id: uuid.UUID | None = None
    task_id: uuid.UUID | None = None
    relation_type: Literal["reads_from", "connected_to", "created_by", "derived_from"] = "connected_to"
    label: str | None = Field(default=None, max_length=200)

    @field_validator("source_id", "agent_id", "task_id")
    @classmethod
    def at_least_one_target(cls, value):
        return value


class WorkspaceColumn(BaseModel):
    name: str = Field(min_length=1, max_length=48)
    type: Literal["text", "number", "date", "datetime", "boolean", "url", "select"] = "text"
    description: str = Field(default="", max_length=300)
    options: list[str] = Field(default_factory=list, max_length=30)


class WorkspaceSourceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(default="", max_length=2000)
    columns: list[WorkspaceColumn] = Field(min_length=4, max_length=18)


class WorkspaceRecordWrite(BaseModel):
    data: dict[str, Any] = Field(min_length=1)


class FilesystemSourceCreate(BaseModel):
    name: str = Field(default="Workspace files", min_length=2, max_length=160)
    relative_path: str = Field(default="tracked_files", min_length=1, max_length=500)


class ChatRequest(BaseModel):
    prompt: str = Field(min_length=1)
    source_ids: list[uuid.UUID] = Field(default_factory=list, max_length=12)
    timezone: str = Field(default_factory=zone)
    retain_memory: bool = True
    create_workspace_if_needed: bool = True
    app_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    attachment_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    # Extra context the agent sees but the thread does not show (e.g. a delivered job's output for a follow-up).
    context: str | None = None
    # The caller has no page that follows the job: the reply comes when it is done.
    wait: bool = False
    # Lets the chat page poll /chat/progress/{request_id} for the answer as it is written.
    request_id: str | None = Field(default=None, max_length=64)
    # It was said aloud, and the answer is read out.
    spoken: bool = False


class ChatSessionUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
