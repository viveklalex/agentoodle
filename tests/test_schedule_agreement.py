"""What is fitted into the window of a model keeps the request."""


def test_fitting_keeps_the_request_at_the_end():
    """The context fitter shortened the END of the planner's message, where the objective is: the model then planned
    its own example. Fitting now cuts the middle."""
    from agentoodle.llm.context import fit

    long_tools = "TOOL " * 30000
    msgs = [{"role": "system", "content": "plan"},
            {"role": "user", "content": f"AVAILABLE_TOOLS={long_tools}\n\nUSER_OBJECTIVE:\nOpen Notepad and type OK"}]
    out = fit(msgs, max_tokens=4096, local=True)
    assert out[-1]["content"].endswith("Open Notepad and type OK")
    assert out[-1]["content"].startswith("AVAILABLE_TOOLS=")


def test_fit_respects_gateway_char_cap_even_for_recent_tool_results(monkeypatch):
    """A job died with HTTP 413 'prompt larger than 60000 characters': the last turns held huge tool results."""
    import json as _json

    from agentoodle.llm.context import fit

    monkeypatch.setenv("INFER_MAX_PROMPT_CHARS", "60000")
    big = _json.dumps([{"app": f"App {i}", "path": f"C:\\\\Program Files\\\\App{i}\\\\app.exe"} for i in range(1500)])
    msgs = [{"role": "system", "content": "agent"}, {"role": "user", "content": "Open Notepad"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "list_apps"}}]},
            {"role": "tool", "content": big}, {"role": "tool", "content": big}]
    out = fit(msgs, max_tokens=65536, local=True)
    assert sum(len(_json.dumps(m.get("content") or "")) for m in out) <= 60000
    assert out[1]["content"] == "Open Notepad"
