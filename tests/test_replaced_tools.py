"""Tools that did what another tool does are gone; whoever used one by its old name goes on with the one that does its work."""
from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import Agent, AgentPermission
from agentoodle.permission_manager import permission_manager
from agentoodle.tools import replaced
from agentoodle.tools.gateway import _given_up, tool_gateway


def test_the_second_ways_are_not_offered_any_more_and_their_work_is_done_by_a_tool_that_is():
    offered = {t["name"] for t in tool_gateway.catalog()}
    assert not offered & {*replaced.REPLACED, *replaced.SAME_WORK}
    assert {"web", "web_collect", "workspace_read", "workspace_list", "workspace_write"} <= offered
    actions = tool_gateway._parameters("web")["properties"]["action"]["enum"]
    assert all(comes["action"] in actions for tool, comes, _ in replaced.REPLACED.values() if tool == "web")


def test_a_call_by_an_old_name_becomes_the_call_of_today():
    assert replaced.call("web_search", {"query": "x", "max_results": 5}) == ("web", {"query": "x", "max_items": 5, "action": "search"})
    assert replaced.call("web_crawl", {"url": "https://a.test", "path_contains": "/docs"}) == ("web", {"url": "https://a.test", "path_contains": "/docs", "action": "crawl"})
    assert replaced.call("mcp__filesystem__list_directory", {"path": "data"}) == ("workspace_list", {"subdirectory": "data"})
    assert replaced.call("mcp__filesystem__read_text_file", {"path": "a.txt", "head": 3}) == ("workspace_read", {"path": "a.txt"})
    assert replaced.call("mcp__filesystem__move_file", {"source": "a"}) == ("mcp__filesystem__move_file", {"source": "a"})      # nothing is guessed
    assert replaced.call("notify", {"message": "x"}) == ("notify", {"message": "x"})
    assert replaced.names(["web_search", "web_fetch", "document_write"]) == ["web", "document_write"]


def test_agents_made_earlier_hold_the_tool_of_today_and_nobody_gets_the_persons_folders():
    with SessionLocal() as db:
        old = ["web_search", "web_fetch", "mcp__filesystem__move_file", "document_write"]
        agent = Agent(name="Old Names Tester", role="researcher", description="x", system_prompt="x", allowed_tools=old)
        off = Agent(name="Old Names Off", role="researcher", description="x", system_prompt="x", allowed_tools=[])
        db.add_all([agent, off])
        db.flush()
        db.add_all([AgentPermission(agent_id=agent.id, resource_type="tool", resource_name=n, permission="execute") for n in old])
        db.add(AgentPermission(agent_id=off.id, resource_type="tool", resource_name="web_search", permission="execute", status="revoked"))
        db.commit()
        assert replaced.move_grants(db) and replaced.move_grants(db) == 0
        db.refresh(agent)
        assert agent.allowed_tools == ["web", "mcp__filesystem__move_file", "document_write"]
        assert permission_manager.can_execute_tool(db, agent, "web") and not permission_manager.can_execute_tool(db, agent, replaced.COMPUTER)
        assert not permission_manager.can_execute_tool(db, off, "web")                    # what was taken away stays away
        assert len(list(db.scalars(select(AgentPermission).where(AgentPermission.agent_id == agent.id, AgentPermission.resource_name == "web",
                                                                 AgentPermission.status == "active")))) == 1


def test_only_a_server_for_the_same_workspace_is_a_second_one():
    server = lambda *folders: {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", *folders]}  # noqa: E731
    assert replaced.second_workspace_server(server("./workspace"))
    assert not replaced.second_workspace_server(server("D:/photos")) and not replaced.second_workspace_server(server("./workspace", "D:/photos"))
    assert not replaced.second_workspace_server({"command": "npx", "args": ["-y", "@playwright/mcp@latest"]})


def test_a_tool_its_maker_gave_up_is_not_offered():
    said = lambda text: {"schema": {"function": {"description": text}}}  # noqa: E731
    assert _given_up(said("DEPRECATED, removed soon. Instead: list_windows")) and _given_up(said("Read a file. DEPRECATED: Use read_text_file instead."))
    assert not _given_up(said("Lists what is deprecated in a project."))
