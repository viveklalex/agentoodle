"""Chat facts, profile memory, capability catalog, the single files tool and honest job status."""
from __future__ import annotations


from agentoodle.capabilities import installer
from agentoodle.capabilities.registry import BY_ID, CATALOG
from agentoodle.db import SessionLocal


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
    from agentoodle.agents.owner_model import owner_text
    from agentoodle.evomind.recall import keywords, relevant
    from agentoodle.evomind.work import remember_shared

    with SessionLocal() as db:
        save_profile(db, {"profession": "data engineer", "facts": ["my project is called Falconwing"]})
        remember_shared(db, "Chat: which database for Falconwing", {"user": "which database for Falconwing",
                                       "assistant": "We chose PostgreSQL over MongoDB because of joins."},
                                       node_type="conversation", memory_type="wm", days=90, provenance={"session_id": "s1"})
        for i in range(30):  # newer, unrelated memories must not push the relevant one out
            remember_shared(db, f"Chat: weather question {i}", {"user": "weather"}, node_type="conversation",
                                           memory_type="wm", days=1, provenance={"session_id": "s2"})
        db.commit()
        found = relevant(db, None, "what database did we pick for Falconwing?", limit=6)
        labels = " ".join(n.label for n in found)
        assert "which database for Falconwing" in labels
        assert not any(n.kind == "user_profile" for n in found) and "Falconwing" in owner_text(db)      # the person's profile lies in the vault, and every agent is told it
        assert "database" in keywords("what database did we pick?")


def test_agent_memory_is_private_and_common_memory_is_the_orchestrators():
    from agentoodle.evomind.work import remember_shared, search_work
    from agentoodle.models import Agent
    from memory_rows import row

    with SessionLocal() as db:
        a = Agent(name="bench-private-a", role="specialist", system_prompt="x", memory_policy={"allow_shared_memory": False})
        b = Agent(name="bench-private-b", role="specialist", system_prompt="x", memory_policy={"allow_shared_memory": False})
        db.add_all([a, b]); db.flush()
        db.add(row("Quokka secret of A", {}, "private", a))
        remember_shared(db, "Common: quokka budget is 5 lakh", {"v": 1})
        db.flush()
        seen_by_b = " ".join(n["title"] for n in search_work(db, "quokka", agent=b))
        assert "secret of A" not in seen_by_b and "Common" in seen_by_b
        seen_by_a = " ".join(n["title"] for n in search_work(db, "quokka", agent=a))
        assert "secret of A" in seen_by_a and "Common" in seen_by_a
        orchestrator = " ".join(n["title"] for n in search_work(db, "quokka"))
        assert "Common" in orchestrator and "secret of A" not in orchestrator
        db.rollback()
