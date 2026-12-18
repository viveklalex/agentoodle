import asyncio
import json

from agentoodle.hitl import controller, supervisor


def _fake(decision):
    class C:
        async def chat(self, *a, **k):
            return {"content": json.dumps({"decision": decision, "reason": "r"})}
    return C


def test_supervisor_allows_and_escalates(monkeypatch):
    import agentoodle.llm.ollama as ol
    monkeypatch.setattr(ol, "OllamaClient", _fake("allow"))
    assert asyncio.run(supervisor.review("open notepad", "mcp__cua__launch_app", {"name": "notepad"}))[0] is True
    monkeypatch.setattr(ol, "OllamaClient", _fake("ask_owner"))
    assert asyncio.run(supervisor.review("open notepad", "mcp__cua__run_script", {}))[0] is False


def test_supervisor_failure_asks_owner(monkeypatch):
    import agentoodle.llm.ollama as ol

    class Broken:
        async def chat(self, *a, **k):
            raise RuntimeError("down")
    monkeypatch.setattr(ol, "OllamaClient", Broken)
    assert asyncio.run(supervisor.review("x", "y", {})) == (False, "supervisor unavailable")


def test_supervised_is_a_mode():
    assert "supervised" in controller.RISK_MODES
