"""What the agents read beside the person's words: help, never a demand."""
from agentoodle.planning import brief


def test_the_agents_get_it_as_help():
    assert brief.for_agents({"brief": {"text": "Know this."}}) == brief.HEAD + "Know this." and "own words come first" in brief.HEAD
    assert brief.for_agents({}) == brief.for_agents(None) == ""


def test_everybody_is_told_what_is_connected(monkeypatch):
    from agentoodle.tools import gateway, ten

    there = [{"name": "int__telegram_001__send_file", "server": "telegram_001"}, {"name": "int__telegram_001__send_message", "server": "telegram_001"},
             {"name": "mcp__notes_002__search", "server": "notes_002"}, {"name": "mcp__cua__click", "server": "cua"}, {"name": "custom__c_to_f", "server": "custom"},
             {"name": "web", "server": "builtin"}]
    assert ten.connected(there) == "- telegram_001: send_file, send_message\n- notes_002: search\n- tools written by agents: custom__c_to_f"
    assert "CONNECTED NOW" in ten.told(there) and "- screen:" in ten.told(there)
    monkeypatch.setattr(gateway.tool_gateway, "catalog", lambda: there)
    assert "telegram_001: send_file" in ten.for_agent() and "request_tool" in ten.for_agent()
    monkeypatch.setattr(gateway.tool_gateway, "catalog", lambda: [])
    assert ten.for_agent() == ""
