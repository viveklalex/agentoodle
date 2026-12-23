"""An agent sees at most ten tools; the small ones still do the work and are what rights, approvals and the record look at."""
import json
import zipfile
from types import SimpleNamespace

from agentoodle.integrations.mcp_bridge import _offered
from agentoodle.mcp_servers.local_files import read_part
from agentoodle.permission_manager import BASELINE_TOOLS, in_sight
from agentoodle.tools import ten
from agentoodle.tools.gateway import tool_gateway


def spec(name, props=(), required=(), about="Does something useful for the person.", **more):
    return {"type": "function", "function": {"name": name, "description": about,
            "parameters": {"type": "object", "properties": {**{p: {"type": "string"} for p in props}, **more}, "required": list(required)}}}


OWN = [s for n, s in tool_gateway._schemas.items() if n in tool_gateway._handlers]
FILES = spec("mcp__computer_files__files", ["action", "path", "destination"], ["action"], "Files. - read: a file. - copy / move: to `destination`.")
SCREEN = [spec(f"mcp__cua__{n}", ["pid", "text"], ["pid"]) for n in ("click", "type_text", *(f"act_{i}" for i in range(15)))]
MAIL = [spec("mcp__mail__search_threads", ["query"], ["query"]), spec("mcp__mail__label_thread", ["thread", "label"], ["thread"])]
ALL = [*OWN, FILES, *SCREEN, *MAIL, spec("custom__tax", ["amount"])]


def test_whatever_is_connected_at_most_ten_are_shown_and_nothing_is_lost():
    seen = ten.shown(ALL)
    assert {t["function"]["name"] for t in seen} <= set(ten.TEN) and len(seen) <= 10 == len(ten.TEN)
    reached = {tool for have in ten.groups(ALL).values() for tool, _ in ten._actions(have).values()}
    assert reached == {s["function"]["name"] for s in ALL}
    assert ten.shown([]) is None and ten.shown(None) is None


def test_a_call_becomes_the_call_of_the_small_tool():
    assert ten.real("files", {"action": "move", "path": "a", "destination": "b"}, ALL) == ("mcp__computer_files__files", {"action": "move", "path": "a", "destination": "b"}, "")
    assert ten.real("screen", {"action": "click", "arguments": {"pid": "3"}}, ALL) == ("mcp__cua__click", {"pid": "3"}, "")
    assert ten.real("screen", {"action": "click", "arguments": json.dumps({"pid": "3"})}, ALL)[1] == {"pid": "3"}
    assert ten.real("mcp__cua__click", {"pid": "3"}, ALL) == ("mcp__cua__click", {"pid": "3"}, "")        # its own name still works


def test_an_action_called_as_a_tool_or_looked_for_in_the_wrong_one_is_found():
    assert ten.real("fetch", {"url": "u"}, ALL) == ("web", {"url": "u", "action": "fetch"}, "")
    assert ten.real("team", {"action": "label_thread", "arguments": {"thread": "1"}}, ALL) == ("mcp__mail__label_thread", {"thread": "1"}, "")
    assert ten.real("apps.search_threads", {"query": "x"}, ALL)[0] == "mcp__mail__search_threads"


def test_the_action_called_just_that_is_meant_before_one_that_sounds_like_it():
    shell = [spec("mcp__terminal__list_processes"), spec("mcp__terminal__run_command", ["command"], ["command"])]
    listing = spec("mcp__computer_files__files", ["action", "path"], ["action"], "Files. - list: a folder. - read: a file.")
    held = [*shell, listing, spec("document_write", ["title"], ["title"])]
    assert ten.real("terminal", {"action": "list", "path": "a"}, held) == ("mcp__computer_files__files", {"path": "a", "action": "list"}, "")


def test_what_is_unclear_is_said_and_never_guessed():
    twice = [*ALL, spec("mcp__playwright__click", ["ref"]), spec("mcp__playwright__open", ["url"])]
    name, args, wrong = ten.real("click", {"ref": "e1"}, twice)
    assert "browser" in wrong and "screen" in wrong and args == {"ref": "e1"}
    assert "needs pid" in ten.real("screen", {"action": "click"}, ALL)[2]
    assert "has no action" in ten.real("web", {"action": "zzz"}, ALL)[2]
    assert ten.real("nothing_like_it", {}, ALL) == ("nothing_like_it", {}, "")


def test_only_a_tool_the_agent_holds_can_be_reached():
    held = [s for s in ALL if s["function"]["name"] in {"web", "document_write", "workspace_read"}]
    assert ten.real("screen", {"action": "click", "arguments": {"pid": "3"}}, held)[0] == "screen"        # no such tool: the gateway refuses it
    assert ten.real("files", {"action": "move", "path": "a"}, held)[2].startswith("files has no action")


def test_who_only_judges_is_offered_nothing_that_leads_it_away():
    agent = lambda **k: SimpleNamespace(**{"is_system": False, "role": "worker", "allowed_tools": [], **k})  # noqa: E731
    assert in_sight(agent()) == {"agent_message", "request_tool", "result_read"}                  # it can ask, it is not led to look things up
    assert {"work_memory_search", "work_memory_record", "skill_search", "skill_run", "agent_message", "request_tool", "result_read"} == in_sight(agent(allowed_tools=["web"]))
    assert in_sight(agent(role="coordinator")) == in_sight(agent(is_system=True)) == BASELINE_TOOLS


def test_what_a_server_offers_for_its_own_upkeep_is_left_out():
    tools = [SimpleNamespace(name="click"), SimpleNamespace(name="set_cursor_theme")]
    assert [t.name for t in _offered(tools, {"not_offered": ["set_cursor_theme"]})] == ["click"] and len(_offered(tools, {})) == 2


def test_any_packed_document_is_read_without_knowing_its_format(tmp_path):
    slides = tmp_path / "talk.pptx"
    with zipfile.ZipFile(slides, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("ppt/slides/slide10.xml", "<p:sld><a:p><a:t>Last words</a:t></a:p></p:sld>")
        z.writestr("ppt/slides/slide2.xml", "<p:sld><a:p><a:t>Second &amp; more</a:t></a:p></p:sld>")
    text = read_part(slides)["text"]
    assert text.index("Second & more") < text.index("Last words")
    plain = tmp_path / "photos.zip"
    with zipfile.ZipFile(plain, "w") as z:
        z.writestr("a/one.jpg", b"\x00\x01")
    assert "a/one.jpg" in read_part(plain)["text"]


def test_an_unknown_format_says_how_to_go_on(tmp_path):
    odd = tmp_path / "model.xyz9"
    odd.write_bytes(b"\x00\x01\x02ODD" * 50)
    out = read_part(odd)
    assert out["ok"] and out["text"] is None and "write a program" in out["note"] and "starts with" in out["kind"]


def test_a_plan_can_ask_for_what_looks_back_and_nothing_else_is_listed_twice():
    from agentoodle.planning.prompt_planner import BY_ITSELF, LOOKS_BACK

    assert LOOKS_BACK < BASELINE_TOOLS and "request_tool" in BY_ITSELF and not BY_ITSELF & LOOKS_BACK


def test_an_action_that_is_not_there_is_named_as_such():
    spec = lambda n: {"type": "function", "function": {"name": n, "description": n, "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}  # noqa: E731
    _, _, wrong = ten.real("files", {"action": "read", "path": "x"}, [spec("document_write"), spec("workspace_write")])
    assert 'no action "read"' in wrong and "request_tool" in wrong
