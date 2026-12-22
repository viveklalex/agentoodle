"""A job that could not start because a connection was missing goes on by itself when the connection is back."""
import asyncio
import json
import uuid

from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.models import ExecutionEvent, Task
from agentoodle.planning import service
from agentoodle.planning.prompt_planner import prompt_planner

AGENT = {"key": "a", "name": "Reader", "role": "researcher", "description": "Reads", "system_prompt": "Read.", "lifecycle_type": "task", "parent_key": None,
         "depends_on": [], "requested_tools": [], "memory_policy": {}}


def _setup(monkeypatch, unmet):
    planned = []

    async def plan(prompt, **kw):
        planned.append(kw)
        return {"summary": "Read", "run_now": True, "schedule": None, "agents": [{**AGENT, "name": f"Reader {uuid.uuid4().hex[:6]}"}], "final_output": "x",
                "unmet_requirements": list(unmet)}

    monkeypatch.setenv("ETHICS_REVIEW", "off")
    monkeypatch.setattr(prompt_planner, "plan", plan)
    monkeypatch.setattr(mcp_bridge, "servers", {"desk": {}, "browser": {}})
    monkeypatch.setattr(mcp_bridge, "disabled_servers", set())
    monkeypatch.setattr(mcp_bridge, "external_tools", {"mcp__desk__x": {"server": "desk"}, "__error__browser": {"error": "down"}})
    return planned


def _resume(task_id):
    done = asyncio.run(service.plan_submission_service.resume_waiting())
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        return str(task_id) in done, task.status, dict(task.trigger_json or {})


def test_it_goes_on_when_the_missing_connection_is_back(monkeypatch):
    unmet = ["the browser is missing"]
    planned = _setup(monkeypatch, unmet)
    with SessionLocal() as db:
        task = asyncio.run(service.plan_submission_service.submit(db, "Fill in the form", run_now=True, trigger={"type": "chat"}, tool_scopes={"t": {"app_ids": []}}))
        tid = task.id
        assert task.status == "needs_configuration" and task.trigger_json["waits_for"]["servers"] == ["browser"]
    assert _resume(tid)[:2] == (False, "needs_configuration") and len(planned) == 1           # still missing: nothing is tried
    mcp_bridge.external_tools["mcp__browser__open"] = {"server": "browser"}
    unmet.clear()
    resumed, status, trigger = _resume(tid)
    assert resumed and status == "queued" and trigger["type"] == "chat" and "waits_for" not in trigger and len(planned) == 2
    with SessionLocal() as db:
        assert db.scalar(select(ExecutionEvent).where(ExecutionEvent.task_id == tid, ExecutionEvent.event_type == "plan.resumed"))
        assert db.get(Task, tid).error is None
    assert not _resume(tid)[0]


def test_it_is_not_tried_for_ever_and_a_stopped_job_stays_stopped(monkeypatch):
    planned = _setup(monkeypatch, ["something else is missing"])
    with SessionLocal() as db:
        tid = asyncio.run(service.plan_submission_service.submit(db, "Do it", run_now=True)).id
    mcp_bridge.external_tools["mcp__browser__open"] = {"server": "browser"}
    assert _resume(tid)[0] and not _resume(tid)[0] and len(planned) == 2                       # the browser was not what it needed: tried once
    with SessionLocal() as db:
        task = db.get(Task, tid)
        task.status, task.trigger_json = "cancelled", {**task.trigger_json, "waits_for": {"servers": ["browser"], "tries": 1}}
        db.commit()
    assert _resume(tid)[:2] == (False, "cancelled")


def test_reading_pages_needs_no_browser(monkeypatch):
    needs = {"web_pages": True}

    async def chat(**kw):
        return {"content": json.dumps({"summary": "Read", "execution_mode": "dag", "run_now": True, "schedule": None, "final_output": "x", "unmet_requirements": [],
                                       "agents": [{**AGENT, "requested_tools": ["mcp__playwright__browser_navigate"]}]}), "_telemetry": {}}

    async def judged(*a, **kw):
        return {**needs, "_apps": []}

    monkeypatch.setattr(prompt_planner.ollama, "chat", chat)
    monkeypatch.setattr(prompt_planner, "judge_needs", judged)
    monkeypatch.setattr("agentoodle.planning.prompt_planner.tool_gateway.catalog",
                        lambda: [{"name": "web_fetch", "description": "Read a page", "server": "native", "parameters": {}}])
    assert not asyncio.run(prompt_planner.plan("Read the two pages and compare"))["unmet_requirements"]
    needs["web_forms"] = True
    assert any("Playwright" in u for u in asyncio.run(prompt_planner.plan("Log in to the page"))["unmet_requirements"])
