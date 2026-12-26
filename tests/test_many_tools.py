"""Few tools are shown whole; very many are searched for, and what is found can be called at once."""
from __future__ import annotations

import json
import time

import pytest

from agentoodle.core import tools
from agentoodle.llm import embeddings
from agentoodle.tools import many, semantic, ten

ACTIONS = {"send_message": ("Sends a message to somebody.", ["to", "text"]), "search_threads": ("Looks for conversations.", ["query"]), "create_event": ("Puts a meeting into the calendar.", ["when"])}


def spec(name, says, needs):
    return {"type": "function", "function": {"name": name, "description": says, "parameters": {"type": "object", "properties": {k: {"type": "string"} for k in needs}, "required": needs}}}


def apps(n):
    return [spec(f"mcp__app{i}__{a}", f"{says} In the program number {i}.", needs) for i in range(n) for a, (says, needs) in ACTIONS.items()]


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.setattr(embeddings, "model", lambda: None)


def test_few_are_shown_and_many_are_searched_for():
    few, lots = tools.Hand(apps(5), room=20_000), tools.Hand(apps(3000) + [spec("mcp__ship__track_parcel", "Tells where a parcel is.", ["number"])], room=20_000)
    assert "find" not in few._shown[-1]["function"]["parameters"]["properties"]["action"]["enum"] and not few.searched
    shown = next(s["function"] for s in lots.shown(None) if s["function"]["name"] == "apps")
    assert len(json.dumps(shown)) < 20_000 and "9001 actions" in shown["description"] and "app0 (3)" in shown["description"] and "more: find without `what` names them all" in shown["description"]
    name, args, wrong = lots.real("apps", {"action": "find", "what": "where is my parcel"})
    assert name == tools.LOOK and not wrong
    began = time.perf_counter()
    first = lots.find(args)["found"][0]
    assert first["action"] == "mcp__ship__track_parcel" and first["takes"]["required"] == ["number"] and "where a parcel is" in first["does"]
    assert time.perf_counter() - began < 2
    assert lots.real("apps", {"action": first["action"], "arguments": {"number": "7"}}) == ("mcp__ship__track_parcel", {"number": "7"}, "")
    assert lots.real("apps", {"action": "track_parcel", "arguments": '{"number": "7"}'}) == ("mcp__ship__track_parcel", {"number": "7"}, "")          # without having looked for it


def test_nothing_is_guessed_and_nothing_is_out_of_reach():
    hand = tools.Hand(apps(400), room=5_000)
    assert "Several apps have send_message" in hand.real("apps", {"action": "send_message", "arguments": {"to": "a", "text": "b"}})[2]
    assert "Look for it with action find" in hand.real("apps", {"action": "dance"})[2]
    assert "needs text" in hand.real("apps", {"action": "mcp__app7__send_message", "arguments": {"to": "a"}})[2]
    look = lambda **k: hand.find({"group": "apps", **k})  # noqa: E731
    assert len(look()["connected"]) == 400 and len(look(app="app7__")["connected"]) == 400 and len(look(app="app399")["actions"]) == 3
    seen, start = [], 0
    while True:                                              # reading on gets everything that fits, not the first few
        got = look(what="message somebody", start=start)
        seen += [f["action"] for f in got["found"]]
        if "more" not in got:
            break
        start = len(seen)
    assert len(seen) == len(set(seen)) == 400
    assert "Nothing connected fits" in look(what="zzz qqq")["note"]


def test_meaning_finds_what_the_words_do_not(monkeypatch):
    monkeypatch.setattr(embeddings, "model", lambda: "m-test")
    monkeypatch.setattr(embeddings, "question", lambda text: [[1.0, 0.0]])
    made = []
    monkeypatch.setattr(embeddings, "embed_many", lambda texts: made.append(len(texts)) or [[1.0, 0.0] if "calendar" in t else [0.0, 1.0] for t in texts])
    those = many.Many(apps(4))
    assert {f["action"].split("__")[-1] for f in those.find("arrange an appointment")["found"][:4]} == {"create_event"} and sum(made) == 12
    those.find("arrange an appointment")
    assert sum(made) == 12                                   # made once
    embeddings._kept.clear()                                 # as after a restart
    those.find("arrange an appointment")
    assert sum(made) == 12 and semantic._read(["none"], "m-test") == {}


def test_what_is_told_to_everybody_stays_short():
    long = ten.connected([{"name": f"mcp__app{i}__{a}"} for i in range(900) for a in ACTIONS])
    assert "- app899: 3 actions" in long and "send_message" not in long and "send_message" in ten.connected([{"name": "mcp__app1__send_message"}])


def test_the_page_shows_what_an_agent_really_has():
    from fastapi.testclient import TestClient

    from agentoodle.config import get_settings
    from agentoodle.main import app

    with TestClient(app) as page:
        shown = page.get("/api/v1/tools/hand", headers={"X-API-Key": get_settings().api_key}).json()
    held = {t["name"]: t for t in shown}
    assert 5 < len(shown) < 25 and "skill_search" in held["skills"]["actions"] and held["web"]["about"] and not any(t["searched"] for t in shown)


def test_a_plugin_nobody_uses_rests_and_starts_again_when_it_is_asked(tmp_path, monkeypatch):
    import asyncio
    import sys

    from agentoodle.integrations import mcp_bridge as b

    server = tmp_path / "plugin.py"
    server.write_text("from mcp.server.fastmcp import FastMCP\nm = FastMCP('p')\n@m.tool()\ndef twice(n: int) -> int:\n    'Doubles a number'\n    return 2 * n\nm.run()\n", encoding="utf-8")
    config = {"transport": "stdio", "command": sys.executable, "args": [str(server)]}

    async def go():
        bridge = b.MCPBridge()
        bridge.servers, bridge.installed = {"plug": config}, {"plug": config}
        monkeypatch.setattr(bridge, "_installed_from_db", lambda: None)
        monkeypatch.setattr(b, "load_toggles", lambda: {})
        try:
            assert await bridge.refresh() == 1 and await bridge.let_rest() == [] and "plug" in bridge._sessions
            monkeypatch.setattr(b, "REST_AFTER", -1)
            bridge._asked["plug"] = 1                            # it is answering somebody
            assert await bridge.let_rest() == []
            bridge._asked["plug"] = 0
            await bridge.sync_toggles()
            assert not bridge._sessions and "mcp__plug__twice" in bridge.external_tools                 # still known
            return await bridge.call("mcp__plug__twice", {"n": 4})
        finally:
            await bridge.close()
    assert asyncio.run(asyncio.wait_for(go(), 60))["content"] == ["8"]
