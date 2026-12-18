"""A schedule survives only when the needs judgement agrees (the 'drink water' example copied into a Notepad job)."""
import asyncio
import json

from agentoodle.planning.prompt_planner import NEEDS, prompt_planner

PLAN = {"summary": "s", "execution_mode": "dag", "run_now": False,
        "schedule": {"kind": "reminder", "message": "Drink water", "cron_expression": "*/5 * * * *", "description": "Every 5 minutes"},
        "agents": [{"key": "a", "name": "A", "role": "worker", "description": "d", "system_prompt": "p",
                    "lifecycle_type": "task", "parent_key": None, "depends_on": [], "requested_tools": [], "memory_policy": {}}],
        "final_output": "done", "unmet_requirements": []}


def _run(monkeypatch, needs_true: set[str]):
    async def fake_chat(messages, model=None, tools=None, temperature=0.2, response_format=None, **_):
        props = (response_format or {}).get("properties", {})
        if "later_or_recurring" in props:
            return {"content": json.dumps({k: k in needs_true for k in NEEDS}), "_telemetry": {}}
        return {"content": json.dumps(PLAN), "_telemetry": {}}

    monkeypatch.setattr(prompt_planner.ollama, "chat", fake_chat)
    monkeypatch.setattr("agentoodle.planning.prompt_planner.tool_gateway.catalog", lambda: [])
    return asyncio.run(prompt_planner.plan("Open Notepad and type a line"))


def test_copied_schedule_is_dropped(monkeypatch):
    result = _run(monkeypatch, set())
    assert result["schedule"] is None and result["run_now"] is True


def test_fitting_keeps_the_request_at_the_end():
    """The context fitter shortened the END of the planner's message, where the objective is: the model then planned
    its own example. Fitting now cuts the middle."""
    from agentoodle.llm.context import fit

    long_tools = "TOOL " * 30000
    msgs = [{"role": "system", "content": "plan"},
            {"role": "user", "content": f"AVAILABLE_TOOLS={long_tools}\n\nUSER_OBJECTIVE:\nOpen Notepad and type OK"}]
    out = fit(msgs, max_tokens=4096)
    assert out[-1]["content"].endswith("Open Notepad and type OK")
    assert out[-1]["content"].startswith("AVAILABLE_TOOLS=")


def test_made_up_tool_of_connected_provider_does_not_block():
    from agentoodle.planning.prompt_planner import substitute_tool

    catalog = [{"name": "mcp__cua__kill_app", "description": "Close (quit) an application window"},
               {"name": "mcp__cua__browser_get_text", "description": "Read the page text and headings in the browser"}]
    names = {c["name"] for c in catalog}
    assert substitute_tool("mcp__cua__close_window", catalog, names) == "mcp__cua__kill_app"
    assert substitute_tool("mcp__cua__browser_get_page_heading", catalog, names) == "mcp__cua__browser_get_text"
    assert substitute_tool("mcp__cua__fly_to_moon", catalog, names) == ""            # dropped, not blocking
    assert substitute_tool("mcp__gmail__send", catalog, names) == "mcp__gmail__send"  # provider missing: still reported
