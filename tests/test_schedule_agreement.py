"""A schedule survives only when the needs judgement agrees (the 'drink water' example copied into a Notepad job)."""
import asyncio
import json

from agentoodle.planning.prompt_planner import NEEDS, prompt_planner

PLAN = {"summary": "s", "execution_mode": "dag", "run_now": False,
        "schedule": {"kind": "reminder", "message": "Drink water", "cron_expression": "*/5 * * * *", "description": "Every 5 minutes"},
        "agents": [{"key": "typist", "name": "Typist", "role": "worker", "description": "Types a line", "system_prompt": "You do the work.",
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


def test_the_sample_is_a_valid_plan():
    """It was too short to be one: the planner used its emergency plan and these tests checked nothing."""
    from agentoodle.planning.prompt_planner import PromptPlan

    assert PromptPlan.model_validate(PLAN).schedule["kind"] == "reminder"


def test_copied_schedule_is_dropped(monkeypatch):
    result = _run(monkeypatch, set())
    assert result["schedule"] is None and result["run_now"] is True


def test_a_first_run_right_away_is_kept_next_to_the_schedule(monkeypatch):
    monkeypatch.setitem(PLAN, "schedule", {"kind": "work", "cron_expression": "0 9 * * *", "timezone": "Asia/Kolkata", "description": "Daily at 9"})
    both = _run(monkeypatch, {"later_or_recurring", "also_now"})
    assert both["schedule"]["cron_expression"] == "0 9 * * *" and both["run_now"] is True
    assert _run(monkeypatch, {"later_or_recurring"})["run_now"] is False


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


def test_fit_respects_gateway_char_cap_even_for_recent_tool_results(monkeypatch):
    """A job died with HTTP 413 'prompt larger than 60000 characters': the last turns held huge tool results."""
    import json as _json

    from agentoodle.llm.context import fit

    monkeypatch.setenv("INFER_MAX_PROMPT_CHARS", "60000")
    big = _json.dumps([{"app": f"App {i}", "path": f"C:\\\\Program Files\\\\App{i}\\\\app.exe"} for i in range(1500)])
    msgs = [{"role": "system", "content": "agent"}, {"role": "user", "content": "Open Notepad"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "list_apps"}}]},
            {"role": "tool", "content": big}, {"role": "tool", "content": big}]
    out = fit(msgs, max_tokens=65536)
    assert sum(len(_json.dumps(m.get("content") or "")) for m in out) <= 60000
    assert out[1]["content"] == "Open Notepad"
