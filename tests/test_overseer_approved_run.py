"""An owner-approved agent action runs as THAT agent (never a broader identity), and a failed tool is reported failed."""
import pytest

from agentoodle.db import SessionLocal
from agentoodle.models import Agent
from agentoodle.overseer import gateway as ovg
from agentoodle.overseer.models import OverseerProposal
from agentoodle.tools import gateway as tg


def _proposal(proposer):
    return OverseerProposal(proposer=proposer, action="send_message", target="", action_hash="h",
                            params={"tool": "int__telegram_001__send_message", "arguments": {"text": "hi"}})


def test_runs_as_the_proposing_agent_and_reports_failure(monkeypatch):
    seen = []

    async def fake_execute(db, agent, name, arguments, task_id=None):
        seen.append(agent.name)
        return {"ok": agent.name == "Messenger", "error": "no write permission"}

    monkeypatch.setattr(tg.tool_gateway, "execute", fake_execute)
    with SessionLocal() as db:
        system = Agent(name="Main Orchestrator", role="coordinator", system_prompt="x.", is_system=True)
        messenger = Agent(name="Messenger", role="specialist", system_prompt="Send.")
        db.add_all([system, messenger])
        db.commit()
        out = ovg._run_tool(db, _proposal(f"agent:{messenger.id}"))
        assert seen == ["Messenger"] and "as Messenger" in out["summary"]
        with pytest.raises(RuntimeError):                       # the system agent lacks the permission: a real failure
            ovg._run_tool(db, _proposal("overseer"))
        with pytest.raises(ValueError):                         # unknown agent: refuse, never borrow another identity
            ovg._run_tool(db, _proposal("agent:00000000-0000-0000-0000-000000000000"))
