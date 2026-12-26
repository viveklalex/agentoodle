"""A desktop job that a restart cut off goes on where it was, and does nothing twice."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from agentoodle.orchestration import desktop_loop as dl
from test_desktop_loop import FakeDesktop


def _run(kind, tools, script, proof, kept=None, cut_at=None):
    """-> (result or None when cut off, what was kept last, what the model was told)"""
    script, told, saved = iter(script), [], []

    async def chat(messages, json_mode=False, schema=None, think=False):
        first, last = messages[0]["content"], messages[-1]["content"]
        if schema is dl.READER_SCHEMA:
            return {"content": json.dumps({"done": proof in last, "missing": "" if proof in last else "not there"})}
        if schema is dl.PLACE_SCHEMA:
            return {"content": json.dumps({"request_names_it": True})}
        told.append(last)
        return {"content": json.dumps(next(script))}

    async def read(_images):
        return None

    real = tools.execute

    async def execute(db, agent, name, args, task_id=None):
        got = await real(db, agent, name, args)
        if cut_at and name.endswith(cut_at):
            raise asyncio.CancelledError                       # it was done, but nobody heard of it any more
        return got

    loop = kind(SimpleNamespace(execute=execute), None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    loop.keep = lambda state: saved.append(json.dumps(state))
    try:
        out = asyncio.run(loop.run("do it on search.test", "", kept))
    except asyncio.CancelledError:
        out = None
    return out, json.loads(saved[-1]), told


def test_the_desktop_goes_on_and_is_told_what_was_running():
    desk = FakeDesktop()
    out, kept, _ = _run(dl.DesktopLoop, desk, [{"action": "launch_app", "args": {"name": "Notes"}}, {"action": "type", "args": {"text": "Hello there"}}], "never", cut_at="type_text")
    assert out is None and "Hello there" in kept["doing"] and any(a.startswith("launch_app") for a in kept["actions"])
    out, _, told = _run(dl.DesktopLoop, desk, [{"action": "done", "args": {"summary": "x"}}], 'value="Hello there"', kept=kept)
    assert out["verified"] and "Hello there" in told[0] and "look first" in told[0]
    assert [c for c, _ in desk.calls].count("type_text") == 1 and [c for c, _ in desk.calls].count("launch_app") == 1


def test_the_state_survives_json_and_stays_small():
    loop = dl.DesktopLoop(None, None, None, None, None, None, None, None)
    loop.numbers, loop.theirs, loop.wrote, loop.own_place, loop.failed = {9: 0}, {9}, {4}, {4: "Doc"}, {"k": (2, "why")}
    loop.used = [{"name": "x", "arguments": {}, "result": {"ok": True, "structured_content": {"tree_markdown": "y" * 90000}}}] * 50
    text = json.dumps(loop.state(messages=[]))
    again = dl.DesktopLoop(None, None, None, None, None, None, None, None)
    again.restore(json.loads(text))
    assert len(text) < 40000 and all(getattr(again, k) == getattr(loop, k) for k in loop.KEEP) and len(again.used) == 50


def test_looking_is_not_acting():
    assert dl.acts(dl.CUA + "click") and not dl.acts(dl.CUA + "list_windows") and not dl.acts("web")
