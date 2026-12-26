"""Chat facts, profile memory, capability catalog, the single files tool and honest job status."""
from __future__ import annotations


from agentoodle.capabilities import installer
from agentoodle.capabilities.registry import BY_ID, CATALOG
from agentoodle.db import SessionLocal
from agentoodle.llm import facts


def test_the_time_comes_from_the_clock_and_what_there_is_from_the_catalog():
    assert "Europe/London" in facts.time_in("Europe/London") and facts.is_zone("Europe/London") and not facts.is_zone("Mars/Base")
    with SessionLocal() as db:
        assert "ClickUp" in facts.in_catalog("ClickUp", db) and "Catalog" in facts.in_catalog("ClickUp", db)
        assert "not in the catalog" in facts.in_catalog("Zorblat", db)


def test_capability_catalog_levels_and_resolution():
    assert {c["level"] for c in CATALOG} == {"base", "on_demand", "integration", "specialist"}
    base = {c["id"] for c in CATALOG if c["level"] == "base"}
    assert {"ffmpeg", "tesseract", "pymupdf", "pandas", "duckdb", "pandoc", "7zip", "git", "jupyter-run"} <= base
    assert not {"blender", "gimp", "comfyui"} & base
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
    assert "C:/Users/me/Documents/Agentoodle" in text and "outputs/" not in text      # one name for one folder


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
