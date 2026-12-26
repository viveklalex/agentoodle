"""Tools that were a second way to do what another tool does. They are gone; this says which tool does their work now, so that agents, saved
workflows, schedules and skills made earlier go on working. Nothing is chosen here: an old name simply means the tool of today."""
from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

_FS = "mcp__filesystem__"          # a second server for the same workspace folder
COMPUTER = "mcp__computer_files__files"

# old name -> (tool, arguments that come with it, {old argument: new argument})
REPLACED: dict[str, tuple[str, dict[str, Any], dict[str, str]]] = {
    "web_search": ("web", {"action": "search"}, {"max_results": "max_items"}),
    "web_fetch": ("web", {"action": "fetch"}, {}),
    "web_crawl": ("web", {"action": "crawl"}, {}),
    "wikipedia_search": ("web", {"action": "wikipedia"}, {"max_results": "max_items"}),
    "mcp__python__list_files": ("workspace_list", {}, {}),
    **{_FS + n: ("workspace_read", {}, {"head": "", "tail": ""}) for n in ("read_file", "read_text_file", "read_multiple_files")},
    **{_FS + n: ("workspace_list", {}, {"path": "subdirectory"}) for n in ("list_directory", "list_directory_with_sizes", "directory_tree", "list_allowed_directories")},
    _FS + "write_file": ("workspace_write", {}, {}),
    "knowledge_catalog": ("workspace_query", {}, {}),
    "knowledge_query": ("workspace_query", {}, {"question": ""}),      # it put a question into SQL or passages by itself, and said "answered" to what it had not understood (2026-12-26)
}
# Their work is done by these too, but one call does not translate into the other: only the name is replaced, in what is planned and written from now on.
SAME_WORK = {**{_FS + n: "workspace_write" for n in ("edit_file", "create_directory")},
             **{_FS + n: COMPUTER for n in ("move_file", "search_files", "get_file_info", "read_media_file")}}


def now(name: str) -> str:
    return REPLACED[name][0] if name in REPLACED else SAME_WORK.get(name, name)


def names(tools: Iterable[str] | None) -> list[str]:
    return list(dict.fromkeys(now(str(t)) for t in tools or []))


def call(name: str, arguments: Any) -> tuple[str, Any]:
    """The call of today for a call by an old name."""
    if name not in REPLACED or not isinstance(arguments, dict):
        return now(name) if name in REPLACED else name, arguments
    tool, comes, other = REPLACED[name]
    return tool, {**{other.get(k, k): v for k, v in arguments.items() if other.get(k, k)}, **comes}


def second_workspace_server(config: Any) -> bool:
    """A file server that only opens the platform's own workspace: the workspace tools do that. One for other folders stays."""
    args = [str(a) for a in (config.get("args") or [])] if isinstance(config, dict) else []
    at = next((i for i, a in enumerate(args) if "server-filesystem" in a), None)
    return at is not None and bool(args[at + 1:]) and all(a.replace("\\", "/").rstrip("/") in {"./workspace", "workspace", "/app/workspace"} for a in args[at + 1:])


def move_grants(db: Session) -> int:
    """Agents that held an old tool hold the one that does its work, on the same terms. Nobody gets the person's own folders this way."""
    from agentoodle.models import Agent, AgentPermission

    moved = 0
    old = [*REPLACED, *(k for k, v in SAME_WORK.items() if v != COMPUTER)]
    for grant in db.scalars(select(AgentPermission).where(AgentPermission.resource_type == "tool", AgentPermission.resource_name.in_(old), AgentPermission.status != "replaced").order_by(AgentPermission.created_at)):
        tool = now(grant.resource_name)
        if grant.status == "active" and db.scalar(select(AgentPermission.id).where(
                AgentPermission.agent_id == grant.agent_id, AgentPermission.resource_type == "tool", AgentPermission.resource_name == tool,
                AgentPermission.permission == grant.permission, AgentPermission.status == "active", AgentPermission.id != grant.id).limit(1)):
            grant.status = "replaced"          # it holds the other one already
        else:
            grant.resource_name = tool
            db.flush()
        moved += 1
    for agent in db.scalars(select(Agent)):
        tools = list(dict.fromkeys(now(t) if t in old else t for t in agent.allowed_tools or []))
        if tools != list(agent.allowed_tools or []):
            agent.allowed_tools = tools
            moved += 1
    db.commit()
    return moved
