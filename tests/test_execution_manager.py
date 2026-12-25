"""Agent Execution Manager: dependency types, failure containment, retry/fallback, timeout, cancellation, checkpoints."""
import asyncio

import pytest
from sqlalchemy import select

from agentoodle.config import get_settings
from agentoodle.db import SessionLocal
from agentoodle.llm.ollama import OllamaError
from agentoodle.models import ExecutionCheckpoint, ExecutionEvent, Task
from agentoodle.orchestration.execution_manager import (
    AgentExecutionManager, build_policies, classify, decide, validate_graph,
)


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(get_settings(), "agent_retry_backoff_seconds", 0.0)
    monkeypatch.setattr(get_settings(), "fallback_model", "")


def _task():
    with SessionLocal() as db:
        task = Task(prompt="test job", status="running", agent_ids=[])
        db.add(task)
        db.commit()
        db.refresh(task)
        db.expunge(task)
        return task


def N(key, parent="lead", **extra):
    return {"key": key, "name": key.title(), "parent_key": parent, "depends_on": [], **extra}


class Script:
    """Fake agent runtime: behaviour per node key; records every call."""

    def __init__(self, behaviour=None):
        self.behaviour = behaviour or {}
        self.calls: list[tuple[str, str | None]] = []
        self.seen: dict[str, dict] = {}

    async def __call__(self, node, deps, missing, model):
        key = node["key"]
        self.calls.append((key, model))
        self.seen[key] = {"deps": sorted(deps), "missing": missing}
        action = self.behaviour.get(key)
        if callable(action):
            return await action(node, deps, missing, model, sum(1 for k, _ in self.calls if k == key))
        if isinstance(action, Exception):
            raise action
        return {"agent_name": node["name"], "output": action if isinstance(action, str) else f"{key} done", "model": model or "base"}


def run_manager(nodes, script, task=None, tweak=None):
    task = task or _task()
    with SessionLocal() as db:
        manager = AgentExecutionManager(db, task, nodes, script, lambda: None, max_parallel=4)
        if tweak:
            tweak(manager)
        summary = asyncio.run(manager.run())
    return manager, summary, task


def test_sequential_parallel_and_failure_containment():
    # lead waits for its assistants (partial results allowed); b and c run in parallel after a.
    nodes = [N("lead", parent=None, depends_on=["a", "b", "c", "d", "e"]),
             N("a"), N("b", depends_on=["a"]), N("c", depends_on=["a"]),
             N("d", depends_on=["b", "c"]),                                   # all_success → blocked by c
             N("e", depends_on=["b", "c"], dependency_mode="all_complete")]   # runs with partial input
    script = Script({"c": PermissionError("tool not allowed")})              # fatal: no retry
    manager, summary, _ = run_manager(nodes, script)
    s = manager.states
    assert s["a"] == s["b"] == s["e"] == s["lead"] == "succeeded"
    assert s["c"] == "failed" and s["d"] == "blocked"
    assert [k for k, _ in script.calls].count("c") == 1                       # fatal errors are not retried
    assert script.calls.index(("a", None)) < script.calls.index(("b", None))  # sequential order respected
    assert "c (failed" in script.seen["e"]["missing"][0]                      # partial input is announced
    assert script.seen["lead"]["deps"] == ["a", "b", "e"]
    assert summary["outcome"] == "partial"                                    # one failure did not fail the job
    with SessionLocal() as db:
        types = set(db.scalars(select(ExecutionEvent.event_type)))
        assert {"node.running", "node.succeeded", "node.failed", "node.blocked"} <= types
        row = db.scalar(select(ExecutionCheckpoint).where(ExecutionCheckpoint.node_key == "d"))
        assert row.state == "blocked" and row.error_class == "dependency" and "c (failed)" in row.reason


def test_any_success_optional_and_data_dependencies():
    nodes = [N("lead", parent=None, depends_on=["any", "opt", "data"]),
             N("good"), N("bad"),
             N("any", depends_on=["good", "bad"], dependency_mode="any_success"),
             N("opt", optional_dependencies=["bad"]),
             N("data", depends_on=["bad"], required_outputs=["bad"], dependency_mode="all_complete")]
    manager, summary, _ = run_manager(nodes, Script({"bad": PermissionError("denied")}))
    s = manager.states
    assert s["any"] == "succeeded" and s["opt"] == "succeeded"
    assert s["data"] == "blocked" and "required output missing" in manager.reasons["data"]
    assert s["lead"] == "succeeded" and summary["outcome"] == "partial"


def test_conditional_branches_and_skip_propagation():
    nodes = [N("lead", parent=None, depends_on=["go", "stop_branch", "after_stop"]),
             N("check"),
             N("go", condition={"node": "check", "op": "contains", "value": "APPROVED"}),
             N("stop_branch", condition={"node": "check", "op": "contains", "value": "REJECTED"}),
             N("after_stop", depends_on=["stop_branch"])]
    manager, summary, _ = run_manager(nodes, Script({"check": "Status: APPROVED"}))
    s = manager.states
    assert s["go"] == "succeeded"
    assert s["stop_branch"] == "skipped" and s["after_stop"] == "skipped"
    assert s["lead"] == "succeeded" and summary["outcome"] == "success"      # skipped is not a failure


def test_retry_then_fallback_model():
    async def flaky(node, deps, missing, model, n):
        if n == 1:
            raise OllamaError("Ollama HTTP 500: runner restarted")
        return {"agent_name": "Flaky", "output": "ok on retry", "model": model or "base"}

    async def needs_fallback(node, deps, missing, model, n):
        if model != "bigger-model":
            raise OllamaError("Ollama HTTP 500: out of memory")
        return {"agent_name": "Fallback", "output": "fallback answer", "model": model}

    nodes = [N("lead", parent=None, depends_on=["flaky", "fb"]), N("flaky"), N("fb", fallback_model="bigger-model")]
    script = Script({"flaky": flaky, "fb": needs_fallback})
    manager, summary, _ = run_manager(nodes, script)
    assert manager.states["flaky"] == "succeeded" and [k for k, _ in script.calls].count("flaky") == 2
    assert manager.states["fb"] == "succeeded" and ("fb", "bigger-model") in script.calls
    assert summary["outcome"] == "success"
    with SessionLocal() as db:
        assert db.scalar(select(ExecutionEvent).where(ExecutionEvent.event_type == "node.fallback")) is not None
        assert db.scalar(select(ExecutionEvent).where(ExecutionEvent.event_type == "node.retrying")) is not None


def test_a_retry_keeps_what_the_first_attempt_found():
    async def twice(node, deps, missing, model, n):
        entry = {"what": f"Job {n}", "url": f"https://jobs.example/{n}", "text": "the advertisement"}
        return {"agent_name": "C", "output": f"answer {n}", "entries": [entry], "unverified": ["a date is not proven"] if n == 1 else []}

    manager, _, _ = run_manager([N("lead", parent=None, depends_on=["c"]), N("c")], Script({"c": twice}))
    assert manager.outputs["c"]["output"] == "answer 2" and [e["what"] for e in manager.outputs["c"]["entries"]] == ["Job 1", "Job 2"]


def test_empty_output_is_retried_and_timeout_is_reported():
    async def empty_then_text(node, deps, missing, model, n):
        return {"agent_name": "E", "output": "" if n == 1 else "<think>hmm</think>real answer"}

    async def slow(node, deps, missing, model, n):
        await asyncio.sleep(5)

    nodes = [N("lead", parent=None, depends_on=["empty", "slow"]), N("empty"), N("slow", max_attempts=1)]

    def tweak(manager):
        manager.policies["slow"].timeout_seconds = 0.1

    manager, summary, _ = run_manager(nodes, Script({"empty": empty_then_text, "slow": slow}), tweak=tweak)
    assert manager.states["empty"] == "succeeded" and manager.outputs["empty"]["output"] == "real answer"
    assert manager.states["slow"] == "timed_out" and manager.errors["slow"]["class"] == "timeout"
    assert manager.states["lead"] == "succeeded"                             # lead aggregates partial results


def test_critical_failure_fails_job_and_checkpoint_resume_skips_done_agents():
    nodes = [N("lead", parent=None, depends_on=["a", "b"], dependency_mode="all_success"), N("a"), N("b")]
    script = Script({"b": PermissionError("not allowed")})
    manager, summary, task = run_manager(nodes, script)
    assert manager.states["lead"] == "blocked" and summary["outcome"] == "failed" and summary["critical_failed"] == ["lead"]
    assert summary["retryable"] is False                                     # a fatal error: no blind requeue

    # Resume: a is restored from its checkpoint; only b and lead run again.
    script2 = Script()
    manager2, summary2, _ = run_manager(nodes, script2, task=task)
    assert [k for k, _ in script2.calls] == ["b", "lead"]
    assert manager2.outputs["a"]["output"] == "a done" and summary2["outcome"] == "success"
    with SessionLocal() as db:
        assert db.scalar(select(ExecutionEvent).where(ExecutionEvent.event_type == "workflow.recovered")) is not None


def test_cancel_one_agent_cancels_its_dependents_only():
    task = _task()

    async def long_running(node, deps, missing, model, n):
        with SessionLocal() as db:  # the user presses Cancel on this agent while it runs
            db.add(ExecutionCheckpoint(task_id=task.id, node_key="__marker", state="pending"))
            row = db.scalar(select(ExecutionCheckpoint).where(ExecutionCheckpoint.task_id == task.id,
                                                              ExecutionCheckpoint.node_key == "slow"))
            row.cancel_requested = True
            db.commit()
        await asyncio.sleep(30)

    nodes = [N("lead", parent=None, depends_on=["slow", "other", "child"]), N("slow"), N("other"),
             N("child", depends_on=["slow"])]
    manager, summary, _ = run_manager(nodes, Script({"slow": long_running}), task=task)
    assert manager.states["slow"] == "cancelled" and manager.states["child"] == "cancelled"
    assert manager.states["other"] == "succeeded" and manager.states["lead"] == "succeeded"


def test_policy_defaults_classification_and_graph_validation():
    nodes = [N("lead", parent=None, depends_on=["a"]), N("a", depends_on=["b"]), N("b")]
    policies = build_policies(nodes)
    assert policies["lead"].mode == "all_complete" and policies["lead"].critical       # leader aggregates
    assert policies["a"].mode == "all_success" and not policies["a"].critical
    assert decide(policies["a"], {"b": "running"}, {})[0] == "wait"
    assert classify(OllamaError("Ollama HTTP 500")) == "recoverable"
    assert classify(OllamaError("Ollama HTTP 404: model not found")) == "fatal"
    assert classify(asyncio.TimeoutError()) == "timeout"
    with pytest.raises(ValueError, match="cycle"):
        validate_graph([N("x", optional_dependencies=["y"]), N("y", depends_on=["x"])])


def test_definition_import_normalises_execution_policy():
    from agentoodle.planning.prompt_planner import definition_to_plan

    definition = {"summary": "Policy test", "agents": [
        {"key": "Lead", "name": "Lead", "system_prompt": "You lead the job and merge results."},
        {"key": "Check", "name": "Check", "parent_key": "Lead", "system_prompt": "You check the launch status."},
        {"key": "Ship", "name": "Ship", "parent_key": "Lead", "system_prompt": "You prepare the shipment plan.",
         "condition": {"node": "Check", "op": "contains", "value": "go"}, "optional_dependencies": ["Check"],
         "max_attempts": 3, "fallback_model": "qwen2.5:7b"},
        {"key": "Report", "name": "Report", "parent_key": "Lead", "system_prompt": "You write the final report.",
         "required_outputs": ["Check"], "dependency_mode": "all_complete"},
    ]}
    plan = definition_to_plan(definition, "UTC")
    by_key = {a["key"]: a for a in plan["agents"]}
    assert by_key["ship"]["condition"]["node"] == "check" and by_key["ship"]["max_attempts"] == 3
    assert "check" in by_key["report"]["depends_on"]                       # data dependency implies a hard edge
    bad = {"summary": "x", "agents": [{"key": "a", "name": "A", "system_prompt": "Lead the job please.",
                                       "condition": {"node": "a", "op": "explodes"}}]}
    with pytest.raises(ValueError):
        definition_to_plan(bad, "UTC")


def test_a_step_is_over_its_time_only_when_nothing_new_comes():
    from agentoodle.hitl.controller import HITL_PAUSE

    async def at_work(node, deps, missing, model, n):
        for _ in range(6):
            await asyncio.sleep(0.1)
            HITL_PAUSE.get().moved()
        return {"agent_name": "W", "output": "all of it"}

    async def stuck(node, deps, missing, model, n):
        HITL_PAUSE.get().moved()
        await asyncio.sleep(5)

    def tweak(manager):
        for key in ("work", "stuck", "timed"):
            manager.policies[key].timeout_seconds = 0.35

    nodes = [N("lead", parent=None, depends_on=["work", "stuck", "timed"]), N("work"), N("stuck", max_attempts=1), N("timed", max_attempts=1, timeout_seconds=20)]
    manager, _, _ = run_manager(nodes, Script({"work": at_work, "stuck": stuck, "timed": at_work}), tweak=tweak)
    assert manager.states["work"] == "succeeded" and manager.states["stuck"] == "timed_out"
    assert manager.states["timed"] == "timed_out"           # a time the plan sets itself is for the whole step
