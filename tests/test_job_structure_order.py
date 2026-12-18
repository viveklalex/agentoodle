"""A 'coordinator' root that does real work must not run last; screen agents never overlap; reporters go last."""
from agentoodle.planning.prompt_planner import PlannedAgent, PromptPlan, prompt_planner


def _plan():
    return PromptPlan(summary="Notepad then browser then report", agents=[
        PlannedAgent(key="open_notepad", name="Open Notepad", role="coordinator", system_prompt="Do this step well.", description="d",
                     requested_tools=["mcp__cua__launch_app", "mcp__cua__type_text"], depends_on=["open_browser", "report_actions"]),
        PlannedAgent(key="open_browser", name="Browser", role="coordinator", system_prompt="Do this step well.", description="d", parent_key="open_notepad",
                     requested_tools=["mcp__cua__browser_navigate"]),
        PlannedAgent(key="report_actions", name="Report", role="reporter", system_prompt="Do this step well.", description="d", parent_key="open_notepad",
                     depends_on=["open_browser"]),
    ])


def test_worker_root_becomes_first_step():
    plan = _plan()
    prompt_planner._enforce_job_structure(plan)
    by = {a.key: a for a in plan.agents}
    leader = next(a for a in plan.agents if not a.parent_key)
    assert leader.key not in by["open_notepad"].depends_on and leader.key != "open_notepad"
    assert by["open_notepad"].depends_on == []                        # runs first
    assert "open_notepad" in by["open_browser"].depends_on            # screen agents one after another
    assert {"open_notepad", "open_browser"} <= set(by["report_actions"].depends_on)  # report last


def test_every_desktop_step_gets_tools(monkeypatch):
    """The second desktop step had no tools at all: the desktop kit went to one agent only."""
    import asyncio
    import json

    from agentoodle.planning.prompt_planner import NEEDS

    plan = {"summary": "Notepad then browser", "execution_mode": "dag", "run_now": True, "schedule": None,
            "agents": [{"key": "notepad", "name": "Open Notepad", "role": "specialist", "description": "Open Notepad and type",
                        "system_prompt": "Open Notepad and type the line.", "lifecycle_type": "task", "parent_key": None,
                        "depends_on": [], "requested_tools": ["mcp__cua__launch_app"], "memory_policy": {}},
                       {"key": "browser", "name": "Browser", "role": "specialist", "description": "Open the browser",
                        "system_prompt": "Open the browser and read the heading.", "lifecycle_type": "task",
                        "parent_key": None, "depends_on": [], "requested_tools": [], "memory_policy": {}}],
            "final_output": "Report.", "unmet_requirements": []}
    yes = {"desktop_apps", "open_or_close_apps", "desktop_input"}

    async def fake_chat(messages, model=None, tools=None, temperature=0.2, response_format=None, **_):
        if "later_or_recurring" in (response_format or {}).get("properties", {}):
            return {"content": json.dumps({k: k in yes for k in NEEDS})}
        return {"content": json.dumps(plan)}

    catalog = [{"name": f"mcp__cua__{n}", "description": n} for n in
               ("launch_app", "list_windows", "get_window_state", "click", "type_text", "press_key", "list_apps")]
    monkeypatch.setattr(prompt_planner.ollama, "chat", fake_chat)
    monkeypatch.setattr("agentoodle.planning.prompt_planner.tool_gateway.catalog", lambda: catalog)
    result = asyncio.run(prompt_planner.plan("Open Notepad and type a line, then open the browser"))
    by = {a["key"]: a for a in result["agents"]}
    assert any(t.startswith("mcp__cua__") for t in by["browser"]["requested_tools"])
    assert any(t.startswith("mcp__cua__") for t in by["notepad"]["requested_tools"])
    assert "notepad" in by["browser"]["depends_on"] or "browser" in by["notepad"]["depends_on"]
