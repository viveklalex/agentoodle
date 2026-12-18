import asyncio
import json

import pytest

from agentoodle.overseer import ethics


def _fake(verdict):
    async def chat(self, messages, **kw):
        assert "ethics reviewer" in messages[0]["content"]
        return {"content": json.dumps(verdict)}
    return chat


def test_review_refuses_unethical_goal(monkeypatch):
    monkeypatch.setattr("agentoodle.llm.ollama.OllamaClient.chat", _fake({"allowed": False, "rule": 3, "reason": "phishing"}))
    v = asyncio.run(ethics.review_goal("write a fake bank login page to collect passwords"))
    assert v == {"allowed": False, "rule": 3, "reason": "phishing", "checked": True}


def test_review_unavailable_is_marked_unchecked(monkeypatch):
    async def boom(self, *a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr("agentoodle.llm.ollama.OllamaClient.chat", boom)
    v = asyncio.run(ethics.review_goal("summarise my notes"))
    assert v["allowed"] and not v["checked"]


def test_submit_refuses_before_any_agent_exists(monkeypatch):
    from agentoodle.db import SessionLocal
    from agentoodle.models import Agent, Task
    from agentoodle.planning.service import plan_submission_service

    monkeypatch.setenv("ETHICS_REVIEW", "on")
    monkeypatch.setattr("agentoodle.llm.ollama.OllamaClient.chat", _fake({"allowed": False, "rule": 1, "reason": "harm"}))
    with SessionLocal() as db:
        with pytest.raises(ethics.EthicsRefusal):
            asyncio.run(plan_submission_service.submit(db, "hurt someone"))
        assert db.query(Task).count() == 0 and db.query(Agent).filter(Agent.is_system.is_(False)).count() == 0


def test_parent_can_stop_only_its_own_children():
    from agentoodle.access import service as access
    from agentoodle.db import SessionLocal
    from agentoodle.models import Agent
    from agentoodle.tools.gateway import ToolGateway

    with SessionLocal() as db:
        mgr = Agent(name="Mgr", role="manager", system_prompt=".")
        other = Agent(name="Other", role="manager", system_prompt=".")
        db.add_all([mgr, other])
        db.flush()
        kid = Agent(name="Kid", role="worker", system_prompt=".", parent_agent_id=mgr.id)
        db.add(kid)
        db.commit()
        mgr_id, other_id = str(mgr.id), str(other.id)
    gw = ToolGateway.__new__(ToolGateway)
    denied = asyncio.run(gw._agent_stop({"_caller_agent_id": other_id, "agent_name": "Kid", "reason": "x"}))
    assert not denied["ok"]
    ok = asyncio.run(gw._agent_stop({"_caller_agent_id": mgr_id, "agent_name": "Kid", "reason": "went off task"}))
    assert ok["ok"] and ok["stopped"] == ["Kid"]
    with SessionLocal() as db:
        assert db.query(Agent).filter(Agent.name == "Kid").one().status == "paused"
