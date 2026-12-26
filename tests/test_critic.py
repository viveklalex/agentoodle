"""The critic stops unsupported answers: an agent that claims work it did not do is sent back until the evidence agrees."""
from __future__ import annotations

import json



class ScriptedOllama:
    """Agent turns and reviewer turns, in order. The reviewer is recognised by its JSON schema request."""

    def __init__(self, agent_turns, critic_turns):
        self.agent_turns, self.critic_turns, self.critic_calls = list(agent_turns), list(critic_turns), 0

    async def chat(self, messages, model=None, tools=None, temperature=0.2, response_format=None, max_tokens=None, think=None):
        if isinstance(response_format, dict) and "problems" in json.dumps(response_format):
            self.critic_calls += 1
            return {"content": json.dumps({"problems": [], "fix": "", "refused": False, **self.critic_turns.pop(0)})}
        return {"content": self.agent_turns.pop(0)}

    async def supports_vision(self, model):
        return False


def test_procedure_summary_keeps_reusable_steps_only():
    from agentoodle.orchestration.desktop_loop import procedure_summary
    text = procedure_summary("top stories on hacker news", [
        {"name": "web", "arguments": {"action": "fetch", "url": "https://news.ycombinator.com", "query": "secret words"}},
        {"name": "mcp__playwright__browser_snapshot", "arguments": {}}])
    assert '"url": "https://news.ycombinator.com"' in text and "secret words" not in text and "snapshot" not in text


# ---------------------------------------------------------------- work that is thinking over what others brought (2026-12-23)
