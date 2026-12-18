"""The default skill library: complete, well-formed, and picked by relevance."""
from agentoodle.skills_library.build import SECTIONS, build, specs
from agentoodle.skills_library.load import LIBRARY, library, parse
from agentoodle.skills_library.select import pick


def test_every_listed_skill_exists_with_all_sections():
    build()
    library.cache_clear()
    names = set(library())
    listed = [l.split("|")[2] for l in (LIBRARY.parent / "catalog_list.txt").read_text(encoding="utf-8").splitlines()
              if l.strip() and not l.startswith("#")]
    assert len(listed) == 243 and not [n for n in listed if n not in names]
    assert len(names) == len(specs()) >= 250
    for path in LIBRARY.rglob("SKILL.md"):
        s = parse(path.read_text(encoding="utf-8"))
        for section in SECTIONS:
            assert f"## {section}" in s["body"], (path, section)
        assert s["triggers"] and s["version"]


def test_pick_is_relevant_and_small():
    assert pick("open my Notion and write a sentence and close it", ["mcp__cua__launch_app"])[:2] == ["computer-use", "notion-desktop"]
    assert pick("find data engineer jobs in Bangalore", ["job_search"]) == ["job-search"]
    assert "email-management" in pick("summarize my unread emails", [])
    assert pick("hello there") == []
    assert len(pick("research the latest AI news and write a report", ["web_search"])) <= 3


def test_choose_uses_meaning_shortlist_and_model(monkeypatch):
    import asyncio
    import json
    from agentoodle.skills_library import select as sel

    monkeypatch.setattr(sel, "shortlist", lambda text, k=10: ["notion-desktop", "computer-use", "job-search"])

    async def chat(messages, schema):
        assert "notion-desktop" in messages[0]["content"] and "weather" not in messages[0]["content"]
        return {"content": json.dumps({"skills": ["notion-desktop", "not-a-candidate"], "reason": "Notion app work"})}

    chosen, how = asyncio.run(sel.choose(chat, "open my notion app and write a note"))
    assert chosen == ["notion-desktop"] and how.startswith("model")


def test_choose_falls_back_without_embeddings(monkeypatch):
    import asyncio
    from agentoodle.skills_library import select as sel

    monkeypatch.setattr(sel, "shortlist", lambda text, k=10: None)
    chosen, how = asyncio.run(sel.choose(None, "find data engineer jobs in Berlin"))
    assert "job-search" in chosen and "trigger" in how
