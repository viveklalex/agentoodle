import asyncio
import json

from agentoodle.hitl import controller, supervisor


def _fake(**answers):
    class C:
        async def chat(self, *a, **k):
            base = {"requested": True, "needed_step": True, "installs": False, "sends": False, "irreversible": False,
                    "outsiders": False, "secrets": False, "reason": "r"}
            return {"content": json.dumps({**base, **answers})}
    return C


def test_supervisor_allows_and_escalates(monkeypatch):
    import agentoodle.llm.ollama as ol
    monkeypatch.setattr(ol, "OllamaClient", _fake())
    assert asyncio.run(supervisor.review("open notepad", "mcp__cua__launch_app", {"name": "notepad"}))[0] is True
    for risk in ({"requested": False, "needed_step": False}, {"installs": True}, {"irreversible": True},
                 {"outsiders": True}, {"secrets": True}, {"sends": True, "requested": False}):
        monkeypatch.setattr(ol, "OllamaClient", _fake(**risk))
        assert asyncio.run(supervisor.review("open notepad", "mcp__cua__run_script", {}))[0] is False


def test_supervisor_missing_answer_asks_owner():
    ok = {"requested": False, "needed_step": True, "installs": False, "sends": False, "irreversible": False,
          "outsiders": False, "secrets": False}
    assert supervisor.decide(ok) is True                                   # a plain needed step
    idle = {**ok, "requested": False, "needed_step": False}
    assert supervisor.decide(idle) is False and supervisor.decide({**idle, "only_calculates": True}) is True      # pointless is not suspicious
    assert not any(supervisor.decide({**idle, "only_calculates": True, k: True}) for k in ("installs", "sends", "irreversible", "outsiders", "secrets"))
    assert supervisor.decide({**idle, "only_looks": True}) is True                                               # reading is free by the owner's rule
    assert not any(supervisor.decide({**idle, "only_looks": True, k: True}) for k in ("installs", "sends", "irreversible", "outsiders", "secrets"))
    assert supervisor.decide({**ok, "sends": True}) is False               # sending needs an explicit request
    assert supervisor.decide({**ok, "sends": True, "requested": True}) is True
    assert supervisor.decide({k: v for k, v in ok.items() if k != "secrets"}) is False   # missing answer


def test_supervisor_failure_asks_owner(monkeypatch):
    import agentoodle.llm.ollama as ol

    class Broken:
        async def chat(self, *a, **k):
            raise RuntimeError("down")
    monkeypatch.setattr(ol, "OllamaClient", Broken)
    assert asyncio.run(supervisor.review("x", "y", {})) == (False, "supervisor unavailable")


def test_supervised_is_a_mode():
    assert "supervised" in controller.RISK_MODES
