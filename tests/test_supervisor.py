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


def test_a_doubt_is_thought_through_and_the_jobs_own_files_are_known(monkeypatch):
    import agentoodle.llm.ollama as ol
    seen = []

    class C:
        async def chat(self, messages, **k):
            seen.append((messages[-1]["content"], k.get("think")))
            fine = bool(k.get("think"))
            return {"content": json.dumps({"requested": fine, "needed_step": fine, "installs": False, "sends": False, "irreversible": False, "outsiders": False,
                                           "secrets": False, "only_calculates": False, "only_looks": False, "reason": "own draft"})}
    monkeypatch.setattr(ol, "OllamaClient", C)
    assert asyncio.run(supervisor.judged("write a letter", "read", {"path": "letter.md"}, made=["outputs/letter.md"]))[0] is True
    assert [t for _, t in seen] == [False, True] and "- outputs/letter.md" in seen[0][0]


def test_thinking_does_not_change_what_is_risky(monkeypatch):
    import agentoodle.llm.ollama as ol
    for risk in ("installs", "irreversible", "outsiders", "secrets"):
        monkeypatch.setattr(ol, "OllamaClient", _fake(**{risk: True}))
        assert asyncio.run(supervisor.judged("x", "y", {}, made=["a.md"]))[0] is False
