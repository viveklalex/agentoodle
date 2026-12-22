"""Chat facts, profile memory, capability catalog, the single files tool and honest job status."""
from __future__ import annotations

from agentoodle.capabilities import installer
from agentoodle.capabilities.registry import BY_ID, CATALOG, resolve
from agentoodle.db import SessionLocal
from agentoodle.llm import facts
from agentoodle.orchestration.execution_manager import tools_failure


def test_clock_questions_are_answered_from_the_clock_only():
    assert "Asia/Kolkata" in facts.time_answer("what time is it ?", "Asia/Kolkata")
    assert facts.time_answer("whats the date today", "Asia/Kolkata")
    assert "Europe/London" in facts.time_answer("what time is it in london", "Asia/Kolkata")
    assert facts.time_answer("what is time complexity of quicksort", "Asia/Kolkata") is None
    assert facts.time_answer("what day is christmas", "Asia/Kolkata") is None


def test_previous_question_comes_from_the_chat_itself():
    history = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "Hi"},
               {"role": "user", "content": "what time is it ?"}, {"role": "assistant", "content": "16:30"}]
    assert "what time is it ?" in facts.previous_answer("what question i asked you before ?", history)
    assert "hello" in facts.previous_answer("what was my first question", history)
    assert "first message" in facts.previous_answer("what did I ask before?", [])


def test_plugin_question_checks_the_catalog():
    with SessionLocal() as db:
        answer = facts.capability_answer("Do we have clickup plugin?", db)
    assert answer and "ClickUp" in answer and "Catalog" in answer


def test_profile_learns_what_the_user_says():
    from agentoodle.agents.fundamentals import fundamentals, learn_from_message, load_profile

    import asyncio
    import json

    from agentoodle.agents.fundamentals import extract_profile, save_profile

    def model_says(*said, says="yes"):
        async def chat(messages, schema):
            if "said" in schema["properties"]:
                return {"content": json.dumps({"said": list(said)})}
            return {"content": json.dumps({"who": "the writer", "says": says})}
        return chat

    def note(words, kind, value, about="the writer", holds="always"):
        return {"words": words, "about": about, "kind": kind, "value": value, "holds": holds}

    def learned(text, *said, **k):
        return asyncio.run(extract_profile(text, model_says(*said, **k)))

    with SessionLocal() as db:
        reply = learn_from_message(db, "remember that I prefer short answers with bullet points")
        # Anything else about the person is understood by the model, not by word patterns.
        assert learn_from_message(db, "my name is Vivek") is None
        patch = learned("my name is Vivek", note("my name is Vivek", "name", "Vivek"))
        assert patch == {"name": "Vivek"}
        # A passing state, a name given to a thing, what the message does not say, and what a second look denies: nothing is saved.
        assert learned("I'm a little tired.", note("I'm a little tired", "fact", "tired", holds="now")) == {}
        assert learned("Create a board called Shop earnings", note("called Shop earnings", "name", "Shop earnings", "a thing or a task")) == {}
        assert learned("What is the newest Python?", note("newest Python is 3.13", "fact", "Python 3.13 is the newest")) == {}
        assert learned("Ravi lives in Berlin", note("lives in Berlin", "location", "Berlin"), says="no") == {}
        save_profile(db, patch)
        db.commit()
        profile = load_profile(db)
        assert reply and "remember" in reply.lower()
        assert profile["name"] == "Vivek"
        text = fundamentals(db, None, "Asia/Kolkata")
    assert "Vivek" in text and "Now:" in text and "capability_search" in text


def test_capability_catalog_levels_and_resolution():
    assert {c["level"] for c in CATALOG} == {"base", "on_demand", "integration", "specialist"}
    base = {c["id"] for c in CATALOG if c["level"] == "base"}
    assert {"ffmpeg", "tesseract", "pymupdf", "pandas", "duckdb", "pandoc", "7zip", "git", "jupyter-run"} <= base
    assert not {"blender", "gimp", "comfyui"} & base
    assert [c["id"] for c in resolve("remove the background from this photo")] == ["rembg"]
    assert resolve("hello") == [] and resolve("what is the capital of france") == []
    assert BY_ID["xcode"]["os"] == ["Darwin"]
    plan = installer.install_plan(BY_ID["conn-email"])
    assert "manual" in plan  # accounts are connected by the person, never installed


def test_single_files_tool(tmp_path, monkeypatch):
    from agentoodle.mcp_servers import local_files as lf

    cfg = tmp_path / "scope.json"
    cfg.write_text('{"mode": "folders", "folders": [{"path": "%s", "write": true}]}' % str(tmp_path).replace("\\", "\\\\"))
    assert lf.files_action("write", path=str(tmp_path / "a.txt"), content="hi", config=cfg)["ok"]
    assert lf.files_action("read", path=str(tmp_path / "a.txt"), config=cfg)["text"].startswith("hi")
    assert lf.files_action("ls", path=str(tmp_path), config=cfg)["ok"]
    outside = lf.files_action("read", path=str(tmp_path.parent / "x.txt"), config=cfg)
    assert not outside["ok"] and "outside" in outside["error"]
    assert "Unknown action" in lf.files_action("fly", config=cfg)["error"]


def test_job_fails_honestly_when_every_tool_failed():
    used = [{"name": "mcp__filesystem__list_directory", "result": {"ok": False, "error": "ENOENT: no such file"}}]
    assert "ENOENT" in tools_failure(used, "I was unable to read the folder.")
    assert tools_failure(used, "Here is the summary of the folder.") is None
    assert tools_failure([{"name": "x", "result": {"ok": True}}], "I was unable to ...") is None


def test_dockerfile_base_python_matches_the_catalog():
    import re
    from pathlib import Path

    from agentoodle.capabilities.registry import BASE_PY

    docker = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(encoding="utf-8")
    arg = re.search(r'ARG BASE_PY="([^"]+)"', docker).group(1)
    assert sorted(arg.split()) == sorted(BASE_PY.split())


def test_agents_are_told_where_files_go(monkeypatch):
    from agentoodle.agents.fundamentals import outputs_text

    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/me/Documents/Agentoodle")
    text = outputs_text()
    assert "C:/Users/me/Documents/Agentoodle" in text and "outputs/" in text


def test_everything_lands_in_shared_memory_and_is_recalled_by_relevance():
    from agentoodle.agents.fundamentals import save_profile
    from agentoodle.memory.manager import keywords, memory_manager

    with SessionLocal() as db:
        save_profile(db, {"profession": "data engineer", "facts": ["my project is called Falconwing"]})
        memory_manager.remember_shared(db, "Chat: which database for Falconwing", {"user": "which database for Falconwing",
                                       "assistant": "We chose PostgreSQL over MongoDB because of joins."},
                                       node_type="conversation", memory_type="wm", days=90, provenance={"session_id": "s1"})
        for i in range(30):  # newer, unrelated memories must not push the relevant one out
            memory_manager.remember_shared(db, f"Chat: weather question {i}", {"user": "weather"}, node_type="conversation",
                                           memory_type="wm", days=1, provenance={"session_id": "s2"})
        db.commit()
        found = memory_manager.relevant(db, None, "what database did we pick for Falconwing?", limit=6)
        labels = " ".join(n.label for n in found)
        assert "which database for Falconwing" in labels
        assert any(n.node_type == "user_profile" for n in found)
        assert "database" in keywords("what database did we pick?")
        again = memory_manager.relevant(db, None, "Falconwing database", exclude_session="s1")
        assert "which database for Falconwing" not in " ".join(n.label for n in again)


def test_agent_memory_is_private_and_common_memory_is_the_orchestrators():
    from agentoodle.memory.manager import memory_manager
    from agentoodle.models import Agent, MemoryNode

    with SessionLocal() as db:
        a = Agent(name="bench-private-a", role="specialist", system_prompt="x", memory_policy={"allow_shared_memory": False})
        b = Agent(name="bench-private-b", role="specialist", system_prompt="x", memory_policy={"allow_shared_memory": False})
        db.add_all([a, b]); db.flush()
        db.add(MemoryNode(agent_id=a.id, scope="private", memory_type="ltm", node_type="fact", label="Quokka secret of A", content={}))
        memory_manager.remember_shared(db, "Common: quokka budget is 5 lakh", {"v": 1})
        db.flush()
        seen_by_b = " ".join(n.label for n in memory_manager.relevant(db, b, "quokka", include_shared=False))
        assert "secret of A" not in seen_by_b and "Common" not in seen_by_b
        seen_by_a = " ".join(n.label for n in memory_manager.relevant(db, a, "quokka", include_shared=False))
        assert "secret of A" in seen_by_a and "Common" not in seen_by_a
        orchestrator = " ".join(n.label for n in memory_manager.relevant(db, None, "quokka", only_matches=True))
        assert "Common" in orchestrator and "secret of A" not in orchestrator
        db.rollback()
