"""Agent Execution Manager — one DAG execution model for every planned job.

    Agent Execution Manager
        ├── Dependency Manager        which agents wait, which run in parallel, what a dependency failure means
        ├── Execution Lifecycle       event-driven scheduler: an agent starts the moment its dependencies resolve
        ├── Failure & Retry Handler   classify errors (recoverable / fatal / timeout), retry with backoff
        ├── Timeout & Cancellation    per-agent timeout, cancel one agent (and its dependents) or the whole job
        ├── Fallback Manager          retry once on a fallback model when retries are exhausted
        ├── Output Manager            validate, normalise and distribute outputs (with budgets) to dependents
        ├── Checkpoint & Recovery     execution_checkpoints rows; resume runs only what did not succeed
        ├── State Manager             pending → waiting → running → succeeded | failed | timed_out | blocked | skipped | cancelled
        └── Execution Logger          node.* execution events (live stream, Executions, Lineage)

Dependency semantics per plan node (all optional; sensible defaults):

    depends_on            hard dependencies (sequential ordering)
    dependency_mode       all_success (default) | any_success | all_complete (run with partial input)
                          — a coordinator waiting on its own assistants defaults to all_complete
    optional_dependencies wait for them if they exist, use their output when available, never block on them
    required_outputs      data dependency: these dependencies must have succeeded with non-empty output
    condition             {"node": key, "op": contains|not_contains|equals|matches|succeeded|failed, "value": ...}
                          — false → the agent is skipped (its dependents treat it as "not taken")
    max_attempts, timeout_seconds, fallback_model, critical (a failed critical agent fails the job; the Job Leader is critical)

A single agent failure never fails the whole job by itself: dependents run with partial results or are marked
blocked, and the job outcome is success, partial or failed.
"""
from __future__ import annotations

import asyncio
import time
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.config import get_settings
from agentoodle.db import SessionLocal
from agentoodle.models import ExecutionCheckpoint
from agentoodle.services.execution_events import add_execution_event
from agentoodle.orchestration import handoff
from agentoodle.orchestration import fan_in
from agentoodle.orchestration import one_by_one
from agentoodle.orchestration import shelf
from agentoodle.orchestration.patterns import choose_routes, judge, map_items, map_spec, refine_spec
from agentoodle.timeutil import now
from agentoodle.turns import fair

TERMINAL = {"succeeded", "failed", "timed_out", "blocked", "skipped", "cancelled"}
NOT_OK = {"failed", "timed_out", "blocked", "cancelled"}
MODES = {"all_success", "any_success", "all_complete"}
EMPTY_MARKERS = ("The model did not return a final text response",)


class WorkflowFailed(RuntimeError):
    """The job cannot produce its deliverable. `retryable` tells the worker whether re-queuing could help."""

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class NodeCancelled(Exception):
    pass


class InvalidOutput(Exception):
    pass


class ToolsFailed(Exception):
    """Every tool the agent called failed, and its answer says it could not do the job: report the real error."""


# ----------------------------------------------------------------------------- policy (Dependency Manager)
@dataclass
class NodePolicy:
    key: str
    depends_on: list[str]
    optional: list[str]
    mode: str
    required_outputs: list[str]
    condition: dict[str, Any] | None
    max_attempts: int
    timeout_seconds: int                          # without anything new; for the whole step when the plan sets it (timed)
    fallback_model: str | None
    critical: bool
    timed: bool = False
    children: list[str] = field(default_factory=list)
    refine: dict[str, Any] | None = None          # patterns.refine_spec: judge + rerun until it passes
    route_to: list[str] = field(default_factory=list)   # router: branches chosen after this node
    routed_by: str | None = None                  # this node is a branch of that router
    map: dict[str, Any] | None = None             # patterns.map_spec: run once per item, gather results

    @property
    def waits_for(self) -> list[str]:
        refs = list(self.depends_on) + [k for k in self.optional if k not in self.depends_on]
        cond = (self.condition or {}).get("node")
        if cond and cond not in refs:
            refs.append(cond)
        return refs


def build_policies(nodes: list[dict[str, Any]]) -> dict[str, NodePolicy]:
    settings = get_settings()
    keys = {n["key"] for n in nodes}
    roots = [n["key"] for n in nodes if not n.get("parent_key")]
    policies: dict[str, NodePolicy] = {}
    for node in nodes:
        key = node["key"]
        children = [n["key"] for n in nodes if n.get("parent_key") == key]
        deps = [d for d in (node.get("depends_on") or []) if d in keys and d != key]
        optional = [d for d in (node.get("optional_dependencies") or []) if d in keys and d != key and d not in deps]
        mode = node.get("dependency_mode")
        if mode not in MODES:
            # A coordinator summarising its own assistants can work with whatever they produced.
            mode = "all_complete" if deps and set(deps) <= set(children) else "all_success"
        condition = node.get("condition") if isinstance(node.get("condition"), dict) else None
        if condition and condition.get("node") not in keys:
            condition = None
        policies[key] = NodePolicy(
            key=key, depends_on=deps, optional=optional, mode=mode,
            required_outputs=[d for d in (node.get("required_outputs") or []) if d in deps],
            condition=condition,
            max_attempts=max(1, min(int(node.get("max_attempts") or settings.agent_max_attempts), 5)),
            timeout_seconds=max(10, min(int(node.get("timeout_seconds") or settings.agent_timeout_seconds), 7200)), timed=bool(node.get("timeout_seconds")),
            fallback_model=(node.get("fallback_model") or settings.fallback_model or None),
            critical=bool(node.get("critical")) if node.get("critical") is not None else key in roots,
            children=children,
            refine=refine_spec(node),
            map=map_spec(node),
            route_to=[k for k in (node.get("route_to") or []) if k in keys and k != key],
        )
    for key, policy in policies.items():          # router branches wait for the router and know who routes them
        for branch in policy.route_to:
            other = policies[branch]
            other.routed_by = key
            if key not in other.depends_on:
                other.depends_on.append(key)
    return policies


def validate_graph(nodes: list[dict[str, Any]]) -> None:
    """Every edge the scheduler waits on (hard, optional, condition) must form a DAG."""
    policies = build_policies(nodes)
    state: dict[str, int] = {}

    def visit(key: str, path: list[str]) -> None:
        if state.get(key) == 2:
            return
        if state.get(key) == 1:
            raise ValueError("Dependency cycle: " + " → ".join(path + [key]))
        state[key] = 1
        for dep in policies[key].waits_for:
            visit(dep, path + [key])
        state[key] = 2

    for key in policies:
        visit(key, [])


def evaluate_condition(condition: dict[str, Any], states: dict[str, str], outputs: dict[str, dict[str, Any]]) -> bool:
    ref = condition.get("node")
    op = str(condition.get("op") or "succeeded")
    value = str(condition.get("value") or "")
    text = str((outputs.get(ref) or {}).get("output") or "")
    if op == "succeeded":
        return states.get(ref) == "succeeded"
    if op == "failed":
        return states.get(ref) in NOT_OK
    if states.get(ref) != "succeeded":
        return False
    if op == "contains":
        return value.lower() in text.lower()
    if op == "not_contains":
        return value.lower() not in text.lower()
    if op == "equals":
        return text.strip().lower() == value.strip().lower()
    if op == "matches":
        try:
            return re.search(value, text, re.I | re.S) is not None
        except re.error:
            return False
    return False


def decide(policy: NodePolicy, states: dict[str, str], outputs: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """Dependency Manager decision for a pending node: ('wait'|'ready'|'blocked'|'skipped'|'cancelled', reason)."""
    deps = policy.depends_on
    dep_states = {d: states.get(d, "pending") for d in deps}
    unresolved = [d for d, s in dep_states.items() if s not in TERMINAL]
    succeeded = [d for d, s in dep_states.items() if s == "succeeded"]

    if policy.mode == "any_success":
        if deps and not succeeded:
            if unresolved:
                return "wait", "waiting for any of: " + ", ".join(unresolved)
            if all(s == "skipped" for s in dep_states.values()):
                return "skipped", "every upstream branch was skipped"
            return "blocked", "no dependency succeeded (" + ", ".join(f"{d}: {s}" for d, s in dep_states.items()) + ")"
    elif unresolved:
        return "wait", "waiting for: " + ", ".join(unresolved)

    # Data dependency: checked once the dependencies resolved, before the mode rules.
    pending_data = [d for d in policy.required_outputs if states.get(d, "pending") not in TERMINAL]
    if pending_data:
        return "wait", "waiting for required output: " + ", ".join(pending_data)
    missing_data = [d for d in policy.required_outputs
                    if states.get(d) != "succeeded" or not str((outputs.get(d) or {}).get("output") or "").strip()]
    if missing_data:
        return "blocked", "required output missing from: " + ", ".join(missing_data)

    if policy.mode != "any_success":
        cancelled = [d for d, s in dep_states.items() if s == "cancelled"]
        if cancelled and policy.mode == "all_success":
            return "cancelled", "upstream cancelled: " + ", ".join(cancelled)
        if deps and all(s == "skipped" for s in dep_states.values()):
            return "skipped", "every upstream branch was skipped"
        bad = [d for d, s in dep_states.items() if s in NOT_OK]
        if bad and policy.mode == "all_success":
            return "blocked", "dependency did not succeed: " + ", ".join(f"{d} ({dep_states[d]})" for d in bad)
        if deps and policy.mode == "all_complete" and not succeeded and not any(s == "skipped" for s in dep_states.values()):
            return "blocked", "none of the dependencies produced output"

    waiting_optional = [d for d in policy.optional if states.get(d, "pending") not in TERMINAL]
    if waiting_optional:
        return "wait", "waiting for optional input: " + ", ".join(waiting_optional)

    if policy.condition:
        ref = policy.condition.get("node")
        if states.get(ref, "pending") not in TERMINAL:
            return "wait", f"waiting for condition source {ref}"
        if not evaluate_condition(policy.condition, states, outputs):
            return "skipped", f"condition not met: {ref} {policy.condition.get('op', 'succeeded')} {policy.condition.get('value', '')}".strip()
    if policy.routed_by:
        chosen = (outputs.get(policy.routed_by) or {}).get("route")
        if states.get(policy.routed_by) == "succeeded" and chosen is not None and policy.key not in chosen:
            return "skipped", f"router {policy.routed_by} chose: {', '.join(chosen) or 'none'}"
    return "ready", ""


# ----------------------------------------------------------------------------- failures (Failure & Retry Handler)
def classify(exc: BaseException) -> str:
    from agentoodle.llm.ollama import OllamaError

    if isinstance(exc, (NodeCancelled,)):
        return "cancelled"
    if isinstance(exc, asyncio.TimeoutError):
        return "timeout"
    if isinstance(exc, ToolsFailed):
        return "fatal"
    if isinstance(exc, InvalidOutput):
        return "recoverable"
    if isinstance(exc, (httpx.TransportError, ConnectionError)):
        return "recoverable"
    if isinstance(exc, OllamaError):
        text = str(exc).lower()
        if any(token in text for token in ("http 4", "not found", "unsupported", "does not support")):
            return "fatal"
        return "recoverable"
    if isinstance(exc, PermissionError):  # includes HumanRejected
        return "fatal"
    text = str(exc).lower()
    if any(token in text for token in ("not allowed", "permission", "not active", "disappeared", "not assigned")):
        return "fatal"
    return "recoverable"


# ----------------------------------------------------------------------------- outputs (Output Manager)
async def normalize_output(result: dict[str, Any]) -> dict[str, Any]:
    text = str(result.get("output") or "")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    if not text or any(marker in text for marker in EMPTY_MARKERS):
        raise InvalidOutput("The agent returned no usable output")
    failure = await tools_failure(result.get("tools_used") or [], text)
    if failure:
        raise ToolsFailed(failure)
    result = dict(result)
    result["output"] = text
    return result


def _tool_error(item: dict[str, Any]) -> str | None:
    value = item.get("result")
    if isinstance(value, dict):
        if value.get("ok") is False or value.get("error") or value.get("isError"):
            return str(value.get("error") or value.get("message") or value)[:400]
        return None
    text = str(value or "")
    if text.lower().startswith(("error", "tool error", "mcp error")) or '"ok": false' in text.lower():
        return text[:400]
    return None


_DELIVERED = """All tools an agent called had failed. ANSWER is what it wrote then. JSON "holds":
- "a result": ANSWER gives what was asked for, for instance from the agent's own knowledge
- "only the failure": ANSWER tells that it could not be done, could not be found or did not work, or what somebody should try, without the result itself"""


async def tools_failure(tools_used: list[dict[str, Any]], answer: str) -> str | None:
    """A node "succeeded" in the past even when every tool failed and the agent wrote "I was unable to...". Then the
    job looked green while doing nothing. Now: all tools failed and the answer holds no result (judged by the model) → the
    node fails with the real tool error, so the person sees what actually went wrong."""
    from agentoodle.llm.judge import ask

    errors = [(str(item.get("name")), _tool_error(item)) for item in tools_used]
    if not errors or any(err is None for _, err in errors):
        return None
    said = await ask(_DELIVERED, f"ANSWER:\n{answer[:3000]}", {"type": "object", "required": ["holds"], "properties": {
        "holds": {"type": "string", "enum": ["a result", "only the failure"]}}}, max_tokens=40)
    if said and said.get("holds") == "a result":
        return None
    name, err = errors[-1]
    return f"Every tool call failed; last: {name}: {err}"


def _also_found(result: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    """What an earlier attempt found stays found: it was sent back for one wrong word, not for what its tools had brought."""
    found = {r["url"]: r for r in [*handoff.entries(before), *handoff.entries(result)]}
    return {**result, handoff.KEPT: list(found.values())} if found else result


def _saved_files(result: dict[str, Any]) -> list[str]:
    """The documents a run saved, as the person finds them on their computer; of a name saved twice the last one."""
    out: dict[str, str] = {}
    for call in result.get("tools_used") or []:
        got = call.get("result") if isinstance(call, dict) else None
        if call.get("name") in {"document_write", "workspace_write"} and isinstance(got, dict) and got.get("ok") and got.get("path"):
            out[str(got["path"])] = str(got.get("path_on_computer") or got.get("on_computer") or got["path"])
    return list(out.values())


def compact_for_checkpoint(result: dict[str, Any]) -> dict[str, Any]:
    tools = []
    for item in result.get("tools_used") or []:
        tools.append({"name": item.get("name"), "arguments": item.get("arguments"),
                      "result": str(item.get("result"))[:1500]})
    return {**{k: v for k, v in result.items() if k != "tools_used"}, "tools_used": tools, **handoff.kept(result)}


# ----------------------------------------------------------------------------- the manager
RunOnce = Callable[[dict[str, Any], dict[str, dict[str, Any]], list[str], str | None], Awaitable[dict[str, Any]]]


class AgentExecutionManager:
    def __init__(self, db: Session, task, nodes: list[dict[str, Any]], run_once: RunOnce,
                 check_workflow_cancel: Callable[[], None], max_parallel: int) -> None:
        self.db = db
        self.task = task
        self.nodes = nodes
        self.by_key = {n["key"]: n for n in nodes}
        self.run_once = run_once
        self.check_workflow_cancel = check_workflow_cancel
        # Sized by the machine's live capacity (memory, CPU, model queue); MAX_PARALLEL_AGENTS=0 means no extra ceiling.
        from agentoodle.capacity import AdaptiveGate
        self.semaphore = AdaptiveGate(max_parallel if max_parallel and max_parallel > 0 else None)
        self.policies = build_policies(nodes)
        self.states: dict[str, str] = {k: "pending" for k in self.by_key}
        self.outputs: dict[str, dict[str, Any]] = {}
        self.errors: dict[str, dict[str, Any]] = {}
        self.reasons: dict[str, str] = {}
        self.running: dict[str, asyncio.Task] = {}
        self.retryable_failure = False
        self.unconfirmed: dict[str, list[str]] = {}   # finished with parts the independent check could not confirm
        self.dependents: dict[str, list[str]] = {k: [] for k in self.by_key}
        for key, policy in self.policies.items():
            for dep in policy.waits_for:
                self.dependents[dep].append(key)

    # ------------------------------------------------------------- state + checkpoints (State/Checkpoint Manager)
    def _agent_id(self, key: str) -> UUID | None:
        raw = self.by_key[key].get("agent_id")
        try:
            return UUID(str(raw)) if raw else None
        except ValueError:
            return None

    def _checkpoint(self, db: Session, key: str) -> ExecutionCheckpoint:
        row = db.scalar(select(ExecutionCheckpoint).where(ExecutionCheckpoint.task_id == self.task.id,
                                                          ExecutionCheckpoint.node_key == key))
        if row is None:
            row = ExecutionCheckpoint(task_id=self.task.id, node_key=key, agent_id=self._agent_id(key))
            db.add(row)
        return row

    def _stop_reason(self) -> str:
        """Why this job was stopped, attributed honestly (the person, or the Overseer with its reason)."""
        from agentoodle.models import Task
        from agentoodle.orchestration.engine import stop_reason

        try:
            with SessionLocal() as db:
                status, error = db.execute(select(Task.status, Task.error).where(Task.id == self.task.id)).one()
                if status not in {"cancel_requested", "cancelled"} and not error:
                    return "interrupted: nobody stopped this job, the platform's own run was cut off"
                return "cancelled: " + stop_reason(error)
        except Exception:  # noqa: BLE001
            return "cancelled"

    def set_state(self, key: str, state: str, *, reason: str = "", attempt: int | None = None, error: str | None = None,
                  error_class: str | None = None, output: dict[str, Any] | None = None, model: str | None = None,
                  level: str = "info", log: bool = True) -> None:
        previous = self.states.get(key)
        self.states[key] = state
        if state in {"running", "succeeded"} and not reason:
            self.reasons.pop(key, None)  # a stale "waiting for …" must not explain a running or finished agent
        if reason:
            self.reasons[key] = reason
        with SessionLocal() as db:
            row = self._checkpoint(db, key)
            row.state = state
            row.reason = reason or (None if state in {"running", "succeeded"} else row.reason)
            if attempt is not None:
                row.attempts = attempt
            if error is not None:
                row.error = error[:4000]
            if error_class is not None or state == "succeeded":
                row.error_class = error_class
            if state == "succeeded":
                row.error = None
            if output is not None:
                row.output = compact_for_checkpoint(output)
            if model:
                row.model = model
            if state == "running" and not row.started_at:
                row.started_at = now()
            if state in TERMINAL:
                row.finished_at = now()
            if log and previous != state or state == "retrying":
                node = self.by_key[key]
                messages = {
                    "waiting": f"{node.get('name', key)} is waiting — {reason}",
                    "running": f"{node.get('name', key)} is running" + (f" (attempt {attempt})" if attempt and attempt > 1 else ""),
                    "retrying": f"{node.get('name', key)} will retry — {reason}",
                    "succeeded": f"{node.get('name', key)} succeeded",
                    "failed": f"{node.get('name', key)} failed — {reason}",
                    "timed_out": f"{node.get('name', key)} timed out — {reason}",
                    "blocked": f"{node.get('name', key)} is blocked — {reason}",
                    "skipped": f"{node.get('name', key)} was skipped — {reason}",
                    "cancelled": f"{node.get('name', key)} was cancelled — {reason}",
                    "recovered": f"{node.get('name', key)} restored from checkpoint",
                }
                add_execution_event(db, f"node.{state}", messages.get(state, f"{key}: {state}")[:1000], task_id=self.task.id,
                                    agent_id=self._agent_id(key), level=level,
                                    details={"node": key, "state": state, "previous": previous, "reason": reason,
                                             "attempt": attempt, "error_class": error_class,
                                             "mode": self.policies[key].mode,
                                             "depends_on": self.policies[key].depends_on})
            db.commit()

    def recover(self) -> int:
        """Recovery Manager: restore agents that already succeeded (or were skipped) in an earlier run of this job."""
        restored = 0
        with SessionLocal() as db:
            rows = list(db.scalars(select(ExecutionCheckpoint).where(ExecutionCheckpoint.task_id == self.task.id)))
            for row in rows:
                if row.node_key not in self.by_key:
                    continue
                if row.state == "succeeded" and row.output:
                    self.states[row.node_key] = "succeeded"
                    self.outputs[row.node_key] = row.output
                    restored += 1
                elif row.state == "skipped":
                    self.states[row.node_key] = "skipped"
                    restored += 1
                else:  # interrupted, failed, blocked or cancelled agents run again
                    row.state, row.cancel_requested, row.error, row.error_class, row.reason = "pending", False, None, None, None
                    row.attempts, row.started_at, row.finished_at = 0, None, None
            if restored:
                add_execution_event(db, "workflow.recovered", f"Resumed from checkpoint: {restored} agent(s) already done, "
                                    f"{len(self.by_key) - restored} to run", task_id=self.task.id,
                                    details={"restored": [k for k, s in self.states.items() if s in {"succeeded", "skipped"}]})
            db.commit()
        return restored

    def _cancel_requests(self) -> set[str]:
        with SessionLocal() as db:
            return set(db.scalars(select(ExecutionCheckpoint.node_key).where(
                ExecutionCheckpoint.task_id == self.task.id, ExecutionCheckpoint.cancel_requested.is_(True))))

    # ------------------------------------------------------------- one agent: retries, timeout, fallback
    async def _run_with_deadline(self, node, trimmed, missing, model, timeout_seconds: float, whole: bool = False):
        """Like wait_for, but time spent waiting for a human (HITL) does not count against the node timeout, and unless `whole` (the plan set a time for this step)
        it runs from the last thing the agent got that was new: an agent that gets on is never stopped."""
        from agentoodle.hitl.controller import HITL_PAUSE, PauseClock

        clock = PauseClock()
        token = HITL_PAUSE.set(clock)
        try:
            job = asyncio.ensure_future(fair(self.run_once(node, trimmed, missing, model)))  # copies the context (clock)
        finally:
            HITL_PAUSE.reset(token)
        started = time.monotonic()
        try:
            while True:
                now = time.monotonic()
                remaining = timeout_seconds + clock.elapsed() - (now - started)
                if clock.last is not None and not whole:
                    remaining = timeout_seconds + clock.elapsed() - clock.waited - (now - clock.last)
                if remaining <= 0 and not clock.paused:
                    job.cancel()
                    try:
                        await job
                    except BaseException:  # noqa: BLE001
                        pass
                    raise asyncio.TimeoutError()
                done, _ = await asyncio.wait({job}, timeout=max(0.05, min(remaining, 2.0)) if remaining > 0 else 2.0)
                if done:
                    return job.result()
        except asyncio.CancelledError:
            job.cancel()
            raise

    async def _replan(self, key: str, node: dict[str, Any], error: str, notes: list[str]) -> str:
        """Ask the planning model for a different approach to this step (recorded in the trace)."""
        from agentoodle.llm.ollama import OllamaClient
        from agentoodle.llm.roles import role_model
        from agentoodle.orchestration.replanner import revise

        have: list[str] = []
        agent_id = self._agent_id(key)
        if agent_id:
            with SessionLocal() as db:
                from agentoodle.models import Agent
                agent = db.get(Agent, agent_id)
                have = list(agent.allowed_tools or []) if agent else []
        goal = f"{self.task.prompt}\n\nThis step: {node.get('description', '')}"
        note = await revise(OllamaClient(), role_model("plan"), goal, error, notes, have)
        if note:
            with SessionLocal() as db:
                add_execution_event(db, "node.replanned", f"{node.get('name', key)}: new approach for the retry",
                                    task_id=self.task.id, agent_id=agent_id, level="info",
                                    details={"node": key, "note": note[:2000], "after_error": error[:500]})
                db.commit()
        return note

    async def _room_on_disk(self, key: str, node: dict[str, Any]) -> None:
        """No step begins on a full drive: what it finds could not be kept. It waits as long as it takes and goes on by itself."""
        from agentoodle import capacity

        if not capacity.disk_full():
            return
        for text, level in ((f"{node.get('name', key)} waits: the computer's drive is almost full ({capacity.disk_free_mb()} MB free)", "warning"),
                            (f"{node.get('name', key)} goes on: there is space again", "info")):
            with SessionLocal() as db:
                add_execution_event(db, "node.waiting_for_space", text, task_id=self.task.id, agent_id=self._agent_id(key), level=level, details={"node": key})
                db.commit()
            while level == "warning" and capacity.disk_full():
                await asyncio.sleep(10)

    async def _tools_there(self, key: str, node: dict[str, Any]) -> None:
        """A step begins when the apps it works with are connected, not before."""
        from agentoodle.integrations.mcp_bridge import mcp_bridge

        def say(kind: str, text: str, level: str) -> None:
            with SessionLocal() as db:
                add_execution_event(db, kind, text, task_id=self.task.id, agent_id=self._agent_id(key), level=level, details={"node": key})
                db.commit()

        if not (down := mcp_bridge.offline(node.get("requested_tools"))):
            return
        say("node.waiting_for_apps", f"{node.get('name', key)} waits until these are connected: {', '.join(down)}", "info")
        if still := await mcp_bridge.wait_for(node.get("requested_tools")):
            say("node.apps_missing", f"{node.get('name', key)} goes on without: {', '.join(still)} (not connected)", "warning")

    def _forget_talk(self, key: str, item: str = "") -> None:
        """A finished step is not gone back to: what its agent said and saw on the way can go."""
        import logging

        from agentoodle.orchestration import working_state
        try:
            working_state.clear(self.task.id, working_state.step_key(self._agent_id(key), f"{key}|{item}"))
        except Exception as exc:  # noqa: BLE001 - it goes with the job at the latest
            logging.getLogger(__name__).debug("talk of %s not cleared: %s", key, exc)

    async def _run_node(self, key: str) -> None:
        try:
            await self._run_node_inner(key)
        finally:
            if self.states.get(key) in TERMINAL and self.states.get(key) != "cancelled":
                self._forget_talk(key)

    async def _run_node_inner(self, key: str) -> None:
        policy = self.policies[key]
        node = self.by_key[key]
        dep_outputs = {d: self.outputs[d] for d in policy.waits_for if d in self.outputs}
        missing = [f"{d} ({self.states.get(d)}: {self.reasons.get(d, '')[:160]})"
                   for d in policy.depends_on + policy.optional if self.states.get(d) in NOT_OK]
        trimmed = handoff.give(await fan_in.for_step(dep_outputs, node, job=self.task.id, about={d: {
            "about": " ".join(str(self.by_key[d].get("description") or "").split())[:200], "state": self.states.get(d), "files": _saved_files(o),
            "in_doubt": [str(u)[:160] for u in o.get("unverified") or []][:5]} for d, o in dep_outputs.items()}), node.get("model"), self.task.id)
        attempts_plan: list[str | None] = [None] * policy.max_attempts
        if policy.fallback_model and policy.fallback_model != node.get("model"):
            attempts_plan.append(policy.fallback_model)
        last_error, last_class = "", "recoverable"
        before: dict[str, Any] = {}                     # the attempt before this one
        best_unverified: dict[str, Any] | None = None   # an answer the critic could not confirm: kept if nothing better comes
        notes: list[str] = []
        for attempt, model in enumerate(attempts_plan, start=1):
            if attempt > 1 and last_error:
                # Re-plan: the retry gets a different approach from the planning model, never a blind repeat.
                note = await self._replan(key, node, last_error, notes)
                if note:
                    notes.append(note)
                    node["replan_note"] = note
            if model:
                with SessionLocal() as db:
                    add_execution_event(db, "node.fallback", f"{node.get('name', key)} falls back to model {model}",
                                        task_id=self.task.id, agent_id=self._agent_id(key), level="warning",
                                        details={"node": key, "model": model, "after_error": last_error[:300]})
                    db.commit()
            self.set_state(key, "running", attempt=attempt, model=model)
            await self._room_on_disk(key, node)
            await self._tools_there(key, node)
            try:
                looked = await self._one_by_one(key, node, dep_outputs, policy.timeout_seconds) if attempt == 1 and not policy.map else None
                if looked:
                    result = looked
                elif policy.map:
                    result = await self._run_map(key, node, policy, trimmed, missing, model, again=attempt > 1)
                else:
                    async with self.semaphore:
                        result = await self._run_with_deadline(node, trimmed, missing, model, policy.timeout_seconds, policy.timed)
                result = await normalize_output(result)
                if not policy.map and not looked:
                    result = before = _also_found(result, before)
                if not policy.map and not looked:       # a list made by many runs, retyped by one agent: what it dropped is put back
                    result["output"] = shelf.whole_list(result["output"], next((r for d in reversed(dep_outputs) if (r := self.outputs[d].get("rows"))), []))
                if result.get("refused"):
                    # Everything this step had to do was refused by the owner: it reported that honestly, but it did
                    # none of its work. Blocked (the owner's decision), never "succeeded"; not retried.
                    self.outputs[key] = result
                    self.set_state(key, "blocked", reason=f"{self._why_not_allowed()}: " + "; ".join(result["refused"])[:280],
                                   attempt=attempt, output=result, error_class="refused", level="warning")
                    return
                if result.get("unverified") and attempt < len(attempts_plan):
                    # The independent check could not confirm the answer: re-plan and try again, keeping this one.
                    best_unverified = result if best_unverified is None or not result.get("no_result") else best_unverified
                    last_error = "The independent check could not confirm: " + "; ".join(map(str, result["unverified"]))[:1500]
                    last_class = "recoverable"
                    self.set_state(key, "retrying", reason=last_error[:300], attempt=attempt, error=last_error,
                                   error_class="unverified", level="warning")
                    continue
                if result.get("no_result"):             # only announcements: what an earlier attempt brought is better, and nothing at all is a failure
                    if best_unverified is None or best_unverified.get("no_result"):
                        best_unverified = None
                        raise RuntimeError("this step brought no result, only announcements of what it would do")
                    result = best_unverified
                if policy.refine:
                    result = await self._refine(key, node, policy, result, trimmed, missing, model)
                if policy.route_to:
                    branches = {b: str(self.by_key[b].get("task") or self.by_key[b].get("name") or b)[:300] for b in policy.route_to}
                    result["route"] = await choose_routes(node, str(result.get("output") or ""), branches)
                    with SessionLocal() as db:
                        add_execution_event(db, "node.routed", f"{node.get('name', key)} routed to: {', '.join(result['route'])}",
                                            task_id=self.task.id, agent_id=self._agent_id(key),
                                            details={"node": key, "route": result["route"], "options": list(branches)})
                        db.commit()
                self.outputs[key] = result
                if result.get("unverified"):
                    self.unconfirmed[key] = [str(u) for u in result["unverified"]][:10]
                self.set_state(key, "succeeded", attempt=attempt, output=result, model=result.get("model"),
                               **({"reason": "finished, but not confirmed: " + "; ".join(self.unconfirmed[key])[:300]}
                                  if key in self.unconfirmed else {}))
                return
            except asyncio.CancelledError:
                self.set_state(key, "cancelled", reason=self._stop_reason(), error_class="cancelled", level="warning")
                raise
            except Exception as exc:  # noqa: BLE001 — every failure is classified, logged and contained here
                from agentoodle.orchestration.engine import WorkflowCancelled

                if isinstance(exc, WorkflowCancelled):
                    raise
                last_class = classify(exc)
                last_error = (f"nothing new for {policy.timeout_seconds}s" if last_class == "timeout" else str(exc)) or type(exc).__name__
                with SessionLocal() as db:
                    add_execution_event(db, "agent.failed" if attempt == len(attempts_plan) or last_class == "fatal" else "agent.attempt_failed",
                                        f"{node.get('name', key)} attempt {attempt} failed: {last_error[:300]}",
                                        task_id=self.task.id, agent_id=self._agent_id(key), level="warning",
                                        details={"node": key, "attempt": attempt, "error_class": last_class})
                    db.commit()
                if last_class == "fatal" or attempt == len(attempts_plan):
                    break
                backoff = get_settings().agent_retry_backoff_seconds * attempt
                self.set_state(key, "retrying", reason=f"{last_class} error: {last_error[:200]} — retry in {backoff:.0f}s",
                               attempt=attempt, error=last_error, error_class=last_class, level="warning")
                await asyncio.sleep(backoff)
        if best_unverified is not None and not best_unverified.get("no_result"):
            # Every retry failed, but an earlier answer exists: deliver it, with its "not confirmed" note, not nothing.
            self.outputs[key] = best_unverified
            self.unconfirmed[key] = [str(u) for u in best_unverified.get("unverified") or []][:10] or ["not confirmed"]
            self.set_state(key, "succeeded", attempt=len(attempts_plan), output=best_unverified,
                           model=best_unverified.get("model"), reason="delivered with unconfirmed parts")
            return
        final_state = "timed_out" if last_class == "timeout" else "failed"
        if last_class != "fatal":
            self.retryable_failure = True
        self.errors[key] = {"error": last_error, "class": last_class}
        self.set_state(key, final_state, reason=last_error[:400], error=last_error, error_class=last_class,
                       attempt=len(attempts_plan), level="error")

    async def _one_by_one(self, key: str, node: dict[str, Any], outputs: dict[str, dict[str, Any]], seconds: float) -> dict[str, Any] | None:
        """A step that decides for each of many found things: the model judges a few at a time, code carries the list. None: an agent does the step."""
        try:
            from agentoodle.jobs.service import PREVIOUS_RUN

            asked = str(getattr(self.task, "prompt", "") or "").partition(PREVIOUS_RUN)[0]
            got = await asyncio.wait_for(one_by_one.run(node, outputs, request=asked), seconds)
        except Exception as exc:  # noqa: BLE001 - the agent does it then
            got = None
            with SessionLocal() as db:
                add_execution_event(db, "node.one_by_one_failed", f"{node.get('name', key)}: {type(exc).__name__}; the agent does it in one go",
                                    task_id=self.task.id, agent_id=self._agent_id(key), level="warning")
                db.commit()
        if not got:
            return None
        n = {k: v for k, v in got["one_by_one"].items() if k != "items"}
        with SessionLocal() as db:
            add_execution_event(db, "node.one_by_one", f"{node.get('name', key)} looked at {n['looked_at']} one by one: {n['taken']} taken",
                                task_id=self.task.id, agent_id=self._agent_id(key), details={"node": key, **n})
            db.commit()
        return {"agent_id": str(self._agent_id(key) or ""), "agent_name": str(node.get("name") or key), "role": node.get("role"), "model": node.get("model"), **got}

    async def _run_map(self, key, node, policy, trimmed, missing, model, again: bool = False):
        """Fan-out at scale: one sub-agent run per item, bounded concurrency, partial failures tolerated.
        The items are the to-do list of the step: each is ticked off with its result, so a restart goes on with the open ones, and `again` (the check
        was not content) does only those anew that failed or were in doubt."""
        from agentoodle.orchestration import working_state

        spec = policy.map or {}
        behind = {d: self.outputs[d] for d in trimmed if d in self.outputs}
        sources = {d: str(o.get("output") or "") for d, o in behind.items()}
        # Every run gets its own entry with its item; all the others' would only be in the way.
        trimmed = handoff.give({d: {**o, handoff.LINKED: handoff.linked(o), handoff.READ: handoff.files_read(o), "tools_used": []} for d, o in behind.items()}, node.get("model"), self.task.id)
        chosen = ((self.outputs.get(spec.get("from") or "") or {}).get("one_by_one") or {}).get("items")      # data from the step before: nobody reads it out of a text again
        items = chosen[: spec.get("max_items") or None] if chosen is not None else await map_items(node, spec, sources, str(getattr(self.task, "prompt", "") or ""))
        if items is None:
            raise RuntimeError(f"map: the list of '{spec.get('over')}' could not be read")
        if not items:
            return {"output": f"There was nothing to do: the results so far hold no {spec.get('over') or 'items'}.", "tools_used": [],
                    "map": {"items": 0, "done": 0, "failed": 0}}
        with SessionLocal() as db:
            add_execution_event(db, "node.map_started", f"{node.get('name', key)}: {len(items)} sub-agent runs "
                                f"({spec.get('concurrency') or 'as many as the machine allows'} at a time)", task_id=self.task.id, agent_id=self._agent_id(key),
                                details={"node": key, "items": len(items), "concurrency": spec["concurrency"]})
            db.commit()
        from agentoodle.capacity import AdaptiveGate
        gate = AdaptiveGate(spec.get("concurrency"))
        results: list[dict[str, Any] | None] = [None] * len(items)
        errors: list[str] = []

        names = working_state.item_keys(key, items)
        ticked, doubted = working_state.items_done(self.task.id, names), {}
        for i, name in enumerate(names):
            if r := ticked.get(name):
                if again and (r.get("unverified") or r.get("no_result")):
                    doubted[i] = r
                else:
                    results[i] = r
        before = sum(r is not None for r in results)
        if before:
            with SessionLocal() as db:
                add_execution_event(db, "node.map_goes_on", f"{node.get('name', key)}: {before} of {len(items)} items were done already, {len(items) - before} to do",
                                    task_id=self.task.id, agent_id=self._agent_id(key), details={"node": key, "done": before, "items": len(items)})
                db.commit()

        async def one(i: int, item: str) -> None:
            sub = {**node, "description": f"{node.get('description', '')}\n\nYour item ({i + 1} of {len(items)}; do this one only): {item}{handoff.of_item(item, behind)}",
                   "map_item": item}
            async with gate:
                try:
                    results[i] = await normalize_output(await self._run_with_deadline(sub, trimmed, missing, model,
                                                                                policy.timeout_seconds, policy.timed))
                    working_state.item_done(self.task.id, names[i], compact_for_checkpoint(results[i]))
                    self._forget_talk(key, item)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — one item failing never fails the whole map
                    errors.append(f"item {i + 1}: {(str(exc) or type(exc).__name__)[:200]}")   # never a blank reason
        await asyncio.gather(*(fair(one(i, it)) for i, it in enumerate(items) if results[i] is None))
        if errors and len(errors) <= max(3, len(items) // 5):       # a few failed: once more at the end. When most fail, the cause lies elsewhere
            errors.clear()
            await asyncio.gather(*(fair(one(i, it)) for i, it in enumerate(items) if results[i] is None))
        results = [r or doubted.get(i) for i, r in enumerate(results)]      # a second try that failed does not take away what the first one brought
        done = [(items[i], r) for i, r in enumerate(results) if r]
        if not done:
            raise RuntimeError("map: every item failed — " + "; ".join(errors[:5]))
        rows = await fan_in.together([(it[:160], str(r.get("output") or "")) for it, r in done], 60000, str(getattr(self.task, "prompt", "") or ""), model or node.get("model"))
        combined = "\n\n".join(f"### {it}\n{text}" for it, text in rows)
        if sum(len(str(r.get("output") or "")) for _, r in done) > 60000:      # each run is kept whole, with its item
            combined += shelf.all_of([{"from": f"{node.get('name', key)}, item {n}", "about": it[:300], "files": _saved_files(r), "in_doubt": [str(u)[:160] for u in r.get("unverified") or []][:5],
                                       "text": str(r.get("output") or "")} for n, (it, r) in enumerate(done, 1)], self.task.id)
        tools = [t for _, r in done for t in (r.get("tools_used") or [])][:400]
        with SessionLocal() as db:
            add_execution_event(db, "node.map_finished", f"{node.get('name', key)}: {len(done)}/{len(items)} items done",
                                task_id=self.task.id, agent_id=self._agent_id(key),
                                level="info" if not errors else "warning",
                                details={"node": key, "done": len(done), "failed": len(errors), "errors": errors[:20]})
            db.commit()
        out = {"output": combined, "tools_used": tools, "map": {"items": len(items), "done": len(done), "failed": len(errors)},
               "rows": [{"what": it.strip().splitlines()[0][:160], "url": next(iter(re.findall(r"https?://[^\s|)\]>\"]+", it)), ""), "files": _saved_files(r)} for it, r in done]}
        # Each item's own check results carry up: unconfirmed parts stay unconfirmed, and if every item was refused
        # by the owner the whole step was refused.
        unverified = [str(u) for _, r in done for u in (r.get("unverified") or [])]
        if errors:
            unverified.insert(0, f"{len(errors)} of {len(items)} items failed")
        if unverified:
            out["unverified"] = unverified[:10]
        if not errors and all(r.get("refused") for _, r in done):
            out["refused"] = [str(p) for _, r in done for p in r["refused"]][:10]
        return out

    def _why_not_allowed(self) -> str:
        """A permission that was refused, or one nobody answered in time: the person must not be told they said no when they did not."""
        from agentoodle.models import ApprovalRequest

        with SessionLocal() as db:
            seen = set(db.scalars(select(ApprovalRequest.status).where(ApprovalRequest.task_id == self.task.id)))
        return "a permission it needed was not answered in time" if "timed_out" in seen and "rejected" not in seen else "the owner refused"

    async def _refine(self, key, node, policy, result, trimmed, missing, model):
        """Reflection / evaluator-optimizer / loop-until: judge, and rerun with the feedback until it passes.
        Work on the computer that was checked part by part is final: running it again to please a reviewer who only sees the
        report would type, click or open everything a second time."""
        if result.get("acted_and_checked"):
            return result
        spec = policy.refine or {}
        if result.get("proved") and spec.get("reviewer", "").lower() in {"", "self", "itself"}:
            return result                                     # the same check has just been made; a reviewer with a view of its own still looks
        for round_no in range(1, spec.get("max_rounds", 3) + 1):
            passed, feedback = await judge(node, str(result.get("output") or ""), {**spec, "used_tools": result.get("tools_used") or []})
            with SessionLocal() as db:
                add_execution_event(db, "node.reviewed", f"{node.get('name', key)} review {round_no}: "
                                    f"{'passed' if passed else 'needs work'}" + (f" — {feedback[:200]}" if feedback else ""),
                                    task_id=self.task.id, agent_id=self._agent_id(key),
                                    level="info" if passed else "warning",
                                    details={"node": key, "round": round_no, "passed": passed, "feedback": feedback[:1500]})
                db.commit()
            if passed or round_no == spec.get("max_rounds", 3):
                if not passed:
                    result = {**result, "unverified": [*(result.get("unverified") or []), f"review not passed: {feedback[:300]}"]}
                return result
            node["replan_note"] = (f"Your previous result was reviewed and fell short. Reviewer feedback: {feedback}\n"
                                   f"Previous result:\n{str(result.get('output') or '')}\nImprove it.")
            self.set_state(key, "running", attempt=round_no + 1, model=model, reason="improving after review")
            async with self.semaphore:
                again = await normalize_output(await self._run_with_deadline(node, trimmed, missing, model, policy.timeout_seconds, policy.timed))
            result = _also_found(again, result)
        return result

    # ------------------------------------------------------------- scheduler (Execution Lifecycle Manager)
    def _propagate_cancel(self, key: str, reason: str) -> None:
        for dependent in self.dependents.get(key, []):
            if self.states.get(dependent) in TERMINAL or dependent in self.running:
                continue
            if key in self.policies[dependent].depends_on and self.policies[dependent].mode == "all_success":
                self.set_state(dependent, "cancelled", reason=f"upstream {key} cancelled ({reason})", error_class="cancelled", level="warning")
                self._propagate_cancel(dependent, reason)

    async def run(self) -> dict[str, Any]:
        try:
            return await self._run()
        except asyncio.CancelledError:          # the worker is stopping: no agent goes on behind the back of a job that was handed over
            for agent in self.running.values():
                agent.cancel()
            await asyncio.gather(*self.running.values(), return_exceptions=True)
            raise

    async def _run(self) -> dict[str, Any]:
        self.recover()
        announced_wait: dict[str, str] = {}
        while True:
            try:
                self.check_workflow_cancel()
            except Exception:
                for running_task in self.running.values():
                    running_task.cancel()
                await asyncio.gather(*self.running.values(), return_exceptions=True)
                for key, state in self.states.items():
                    if state not in TERMINAL:
                        self.set_state(key, "cancelled", reason="job stopped", error_class="cancelled", level="warning")
                raise
            for key in self._cancel_requests():
                if self.states.get(key) in TERMINAL:
                    continue
                if key in self.running:
                    self.running[key].cancel()
                else:
                    self.set_state(key, "cancelled", reason=self._stop_reason(), error_class="cancelled", level="warning")
                self._propagate_cancel(key, self._stop_reason())

            progressed = True
            while progressed:
                progressed = False
                for key in self.by_key:
                    if self.states[key] not in {"pending", "waiting"} or key in self.running:
                        continue
                    verdict, reason = decide(self.policies[key], self.states, self.outputs)
                    if verdict == "wait":
                        if announced_wait.get(key) != reason:
                            announced_wait[key] = reason
                            self.set_state(key, "waiting", reason=reason, log=self.states[key] != "waiting")
                        continue
                    if verdict == "ready":
                        self.running[key] = asyncio.create_task(fair(self._run_node(key)), name=f"agent:{key}")
                        self.states[key] = "starting"
                    else:
                        self.set_state(key, verdict, reason=reason, error_class="dependency" if verdict == "blocked" else None,
                                       level="warning" if verdict in {"blocked", "cancelled"} else "info")
                    progressed = True

            if not self.running:
                stuck = [k for k, s in self.states.items() if s not in TERMINAL]
                for key in stuck:  # cannot happen for a valid DAG; never hang
                    self.set_state(key, "blocked", reason="unresolvable dependency", error_class="dependency", level="error")
                break
            done, _ = await asyncio.wait(self.running.values(), timeout=2, return_when=asyncio.FIRST_COMPLETED)
            for finished in done:
                key = next(k for k, t in self.running.items() if t is finished)
                del self.running[key]
                try:
                    finished.result()
                except asyncio.CancelledError:
                    if self.states.get(key) not in TERMINAL:
                        self.set_state(key, "cancelled", reason=self._stop_reason(), error_class="cancelled", level="warning")
                    self._propagate_cancel(key, self._stop_reason())
                except Exception as exc:  # WorkflowCancelled from inside an agent
                    from agentoodle.orchestration.engine import WorkflowCancelled

                    if isinstance(exc, WorkflowCancelled):
                        raise
                    self.errors[key] = {"error": str(exc), "class": classify(exc)}
                    self.set_state(key, "failed", reason=str(exc)[:400], error=str(exc), error_class=classify(exc), level="error")
        return self.summary()

    # ------------------------------------------------------------- outcome (Error Propagation)
    def summary(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for state in self.states.values():
            counts[state] = counts.get(state, 0) + 1
        critical_bad = [k for k, p in self.policies.items() if p.critical and self.states.get(k) in NOT_OK]
        any_bad = [k for k, s in self.states.items() if s in NOT_OK]
        # A step that finished without the check confirming it is not a full success: the job says so.
        outcome = "failed" if critical_bad else ("partial" if any_bad or self.unconfirmed else "success")
        return {
            "outcome": outcome, "counts": counts, "critical_failed": critical_bad,
            "unconfirmed": {k: v for k, v in self.unconfirmed.items()},
            "nodes": {k: {"state": s, "reason": self.reasons.get(k, ""), **({"error": self.errors[k]} if k in self.errors else {})}
                      for k, s in self.states.items()},
            "retryable": self.retryable_failure,
        }
