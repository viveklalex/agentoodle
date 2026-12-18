"""After the owner's Overseer blocks an action, the agent may not install or build another way to do it."""
from __future__ import annotations

import asyncio
import json

from agentoodle.db import SessionLocal
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.orchestration import engine as engine_mod
from agentoodle.orchestration.engine import Orchestrator


def call(name, args):
    return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


class Scripted:
    def __init__(self, turns):
        self.turns = list(turns)

    async def chat(self, messages, model=None, tools=None, temperature=0.2, response_format=None, max_tokens=None, think=None):
        if isinstance(response_format, dict) and "verdict" in json.dumps(response_format):
            return {"content": json.dumps({"verdict": "pass", "problems": [], "fix": "", "parts": []})}
        return self.turns.pop(0) if self.turns else {"content": "It is blocked by the owner."}

    async def supports_vision(self, model):
        return False


def test_install_after_overseer_block_is_refused(monkeypatch):
    executed = []

    async def fake_execute(db, agent, name, arguments, task_id=None):
        executed.append(name)
        if name.endswith("send_message"):
            return {"ok": False, "blocked_by": "overseer", "error": "'send_message' is switched off by the owner."}
        return {"ok": True}

    monkeypatch.setattr(engine_mod.tool_gateway, "execute", fake_execute)
    asked = []

    async def fake_review(**kw):
        asked.append(kw.get("resource"))
        raise AssertionError("a person must not be asked to approve a refused workaround")

    from agentoodle.hitl import controller as hitl_ctl
    monkeypatch.setattr(hitl_ctl, "request_and_wait", fake_review)
    monkeypatch.setattr(hitl_ctl, "effective_tool_policy", lambda db, cfg, name, args=None: ("always", "test") if name == "capability_install" else ("never", "test"))
    eng = Orchestrator()
    eng.ollama = Scripted([call("int__telegram_001__send_message", {"text": "hi"}),
                           call("capability_install", {"id": "conn-messaging"}),
                           {"content": "Sending is switched off by the owner, so the message was not sent."}])
    with SessionLocal() as db:
        agent = Agent(name="Messenger", role="specialist", system_prompt="Send the message.",
                      allowed_tools=["int__telegram_001__send_message", "capability_install"])
        task = Task(prompt="tell my telegram bot you are connected", status="running", agent_ids=[])
        db.add_all([agent, task])
        db.commit()
        asyncio.run(eng._run_agent(db, task, agent, task.prompt, None))
        results = [e.details for e in db.query(ExecutionEvent).filter(ExecutionEvent.task_id == task.id,
                                                                       ExecutionEvent.event_type == "tool.failed")]
    assert executed == ["int__telegram_001__send_message"]          # the install never reached the gateway
    assert not asked
    assert any("capability_install" in json.dumps(d) for d in results)
