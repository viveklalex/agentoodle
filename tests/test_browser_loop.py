"""A browser job goes the way of every other agent's: whole pages, all its thinking, all its tools. The desktop loop cuts nothing either."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentoodle.orchestration import desktop_loop as dl


def test_an_agent_with_the_browser_has_no_loop_of_its_own():
    assert not dl.wants(SimpleNamespace(allowed_tools=["mcp__playwright__browser_navigate", "mcp__playwright__browser_click"], metadata_json={}))
    assert dl.wants(SimpleNamespace(allowed_tools=["mcp__cua__click"], metadata_json={}))


@pytest.mark.parametrize("tool", ["browser_navigate", "browser_click", "browser_type", "browser_press_key", "browser_navigate_back"])
def test_after_each_step_the_whole_page_comes_with_the_answer(monkeypatch, tool):
    from agentoodle.integrations.mcp_bridge import mcp_bridge
    from agentoodle.permissions import permission_engine
    from agentoodle.tools.gateway import tool_gateway

    page = "- text: line of a long page\n" * 900 + '- text "Notify Me" [ref=e900]'
    asked = []

    async def call(name, args):
        asked.append(name.split("__")[-1])
        return {"ok": True, "content": [page if name.endswith("snapshot") else "done"]}
    names = ("browser_snapshot", "browser_take_screenshot", tool)
    monkeypatch.setattr(mcp_bridge, "external_tools", {f"mcp__playwright__{n}": {"server": "playwright", "remote_name": n} for n in names})
    monkeypatch.setattr(mcp_bridge, "call", call)
    monkeypatch.setattr(permission_engine, "can_use_tool", lambda *a, **kw: True)
    monkeypatch.setattr("agentoodle.llm.context.window", lambda model: (776_870, True))
    agent = SimpleNamespace(model_name="nvidia/nemotron-3.5-super-vl-120b-a12b")
    got = asyncio.run(tool_gateway._call_mcp(agent, f"mcp__playwright__{tool}", {}))
    assert asked == [tool, "browser_snapshot"] and "Notify Me" in " ".join(got["content"])
    asked.clear()
    asyncio.run(tool_gateway._call_mcp(agent, "mcp__playwright__browser_take_screenshot", {}))
    assert asked == ["browser_take_screenshot"]                    # a picture changes nothing


def test_the_screen_agent_sees_the_whole_window_and_keeps_all_it_saw():
    rows = "\n".join(f'- [{i}] Text "row {i} of a long results page"' for i in range(900)) + "\n- [900] Pane\n- [901] Text \"₹ 20,045.00\""

    async def execute(db, agent, name, args, task_id=None):
        if name.endswith("list_windows"):
            return {"ok": True, "structured_content": {"windows": [{"window_id": i, "pid": i, "title": f"Window {i}"} for i in range(1, 31)]}}
        return {"ok": True, "structured_content": {"tree_markdown": rows, "window_title": "Window 1", "snapshot_id": "s"}}
    loop = dl.DesktopLoop(SimpleNamespace(execute=execute), None, SimpleNamespace(), SimpleNamespace(id=None), None, None, lambda *a: None, lambda *a: None)
    loop.current = {"pid": 1, "window_id": 1, "title": "Window 1"}
    loop.theirs = set()
    seen = asyncio.run(loop.observe())
    assert "Window 30" in seen and "row 0 " in seen and "row 899" in seen and "₹ 20,045.00" in seen and "(area 900)" not in seen
    assert "₹ 20,045.00" in loop.seen["Window 1"]


def test_a_screen_job_that_gets_on_has_no_last_step(monkeypatch):
    monkeypatch.setattr(dl, "STAGE_STEPS", 3)
    left = {"parts": 40}

    async def chat(messages, json_mode=False, schema=None, think=False):
        if left["parts"] <= 0:
            return {"content": json.dumps({"thought": "all of it", "actions": [{"action": "done", "args": {"summary": "all done"}}]})}
        return {"content": json.dumps({"thought": "on", "actions": [{"action": "wait", "args": {"seconds": len(loop.actions) % 9 + 1}}]})}
    loop = dl.DesktopLoop(SimpleNamespace(), None, SimpleNamespace(), SimpleNamespace(id=None), chat, None, lambda *a: None, lambda *a: None)

    async def observe(read=False):
        loop.last_sig = str(len(loop.actions))
        return "screen"

    async def judge(goal, said=""):
        left["parts"] -= 1
        return {"done": left["parts"] <= 0, "missing": "more", "getting_on": True}

    async def act(action, args):
        return "waited"

    loop.observe, loop.judge, loop.act = observe, judge, act
    loop.follow_place = lambda action: asyncio.sleep(0)
    out = asyncio.run(loop.run("a long job", ""))
    assert out["verified"] and len(loop.actions) > 96              # 96 steps used to be the end, however well it went
