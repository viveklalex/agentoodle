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


def test_the_guard_knows_which_files_a_program_would_write_over(monkeypatch, tmp_path):
    """It blocked the very table the owner had asked for, because saving a file "could" write over one (2026-12-25). Now it is told, and a copy is there."""
    from pathlib import Path
    from types import SimpleNamespace

    import agentoodle.config as config
    import agentoodle.llm.ollama as ol
    from agentoodle.cognition import undo

    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "plan.xlsx").write_text("last year's plan")
    (tmp_path / "outputs" / "private.xlsx").write_text("not named")
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setenv("COGNITION_SNAPSHOT_DIR", str(tmp_path / "copies"))
    seen = []

    class C:
        async def chat(self, messages, **k):
            seen.append(messages[-1]["content"])
            return {"content": json.dumps({"requested": True, "needed_step": True, "installs": False, "sends": False, "irreversible": False, "outsiders": False, "secrets": False,
                                           "only_calculates": False, "only_looks": False, "reason": "r"})}
    monkeypatch.setattr(ol, "OllamaClient", C)
    judge = lambda tool, args: asyncio.run(supervisor.judged("make a plan", tool, args))  # noqa: E731
    judge("mcp__python__run_python", {"code": "df.to_excel('outputs/plan.xlsx')"})
    assert "- outputs/plan.xlsx: a copy was kept" in seen[-1] and "private.xlsx" not in seen[-1]
    assert [p.read_text() for p in (tmp_path / "copies").iterdir()] == ["last year's plan"]
    judge("mcp__python__run_python", {"code": "df.to_excel('outputs/plan.xlsx')"})
    assert len(list((tmp_path / "copies").iterdir())) == 1                                    # the same content is not kept twice
    judge("mcp__python__run_python", {"code": "df.to_excel('outputs/new.xlsx')"})
    assert "- none:" in seen[-1] and "have no copy" in seen[-1]
    judge("mcp__cua__launch_app", {"name": "notepad"})
    assert "FILES NAMED IN THIS PROGRAM" not in seen[-1]
    monkeypatch.setattr(undo, "MAX_BYTES", 3)
    (tmp_path / "outputs" / "plan.xlsx").write_text("changed since then")
    judge("mcp__python__run_python", {"code": "df.to_excel('outputs/plan.xlsx')"})
    assert "outputs/plan.xlsx: no copy could be kept" in seen[-1] and Path(tmp_path / "outputs" / "plan.xlsx").exists()


def test_the_guard_says_what_an_action_does_before_it_judges():
    """Ticking first, it read over a last line that deleted the outputs folder (trial, 2026-12-25)."""
    assert list(supervisor._SCHEMA["properties"])[0] == "does" and list(supervisor._SCHEMA["properties"])[-1] == "reason" and "does" in supervisor._SCHEMA["required"]


def test_a_mere_movement_in_the_program_is_not_suspicious_and_every_risk_still_is():
    """Escape for the sign-in box in front of the page was blocked, and the person's request came to nothing (2026-12-27)."""
    from agentoodle.hitl import supervisor

    plain = {k: False for k in supervisor._QUESTIONS}
    assert not supervisor.decide(plain) and supervisor.decide({**plain, "only_moves": True})
    for risk in ("installs", "sends", "irreversible", "outsiders", "secrets"):
        assert not supervisor.decide({**plain, "only_moves": True, risk: True})
    assert "only_moves" in supervisor._SCHEMA["required"] and "- only_moves: " in supervisor._SYSTEM
