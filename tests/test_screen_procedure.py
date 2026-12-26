"""What worked on the screen is remembered as steps to use again, without the words of that one job."""
from __future__ import annotations


def test_procedure_summary_keeps_reusable_steps_only():
    from agentoodle.orchestration.desktop_loop import procedure_summary
    text = procedure_summary("top stories on hacker news", [
        {"name": "web", "arguments": {"action": "fetch", "url": "https://news.ycombinator.com", "query": "secret words"}},
        {"name": "mcp__playwright__browser_snapshot", "arguments": {}}])
    assert '"url": "https://news.ycombinator.com"' in text and "secret words" not in text and "snapshot" not in text
