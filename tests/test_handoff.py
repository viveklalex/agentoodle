"""What the next agent gets: whole results where they fit, and the entries behind them."""
from agentoodle.orchestration import handoff as h


def found(*rows):
    return {"tools_used": [{"name": "web_collect", "arguments": {}, "result": {"ok": True, "items": list(rows)}}]}


A = {"title": "Blue pump large", "url": "https://x.example/p/1", "text": "blue text", "facts": {"by": "Acme"}}
B = {"title": "Red pump large", "url": "https://x.example/p/12", "text": "red text"}


def test_short_results_stay_whole_and_long_ones_give_way():
    assert h.shares({"a": 100, "b": 9000}, 5000) == {"a": 100, "b": 4900}
    assert h.shares({"a": 100, "b": 200}, 5000) == {"a": 100, "b": 200}


def test_the_entries_a_result_names_go_along():
    out = h.give({"finder": {"output": "1. Blue pump large https://x.example/p/1", **found(A, B)}, "reader": {"output": "r" * 8000}}, None)
    assert "blue text" in out["finder"]["output"] and "Acme" in out["finder"]["output"] and "red text" not in out["finder"]["output"].split("ALSO FOUND")[0]
    assert len(out["reader"]["output"]) == 8000


def test_a_link_is_not_mistaken_for_a_longer_one():
    assert h.named_in("see https://x.example/p/12.", [A, B]) == [B]
    assert h.named_in("the red pump, large", [A, B]) == [B]
    assert h.named_in("something else", [A, B]) == []


def test_one_item_gets_its_own_entry():
    text = h.of_item('{"title":"Red pump large","link":"https://x.example/p/12"}', {"chooser": {"output": "x"}, "finder": {"output": "", **found(A, B)}})
    assert "red text" in text and "blue text" not in text
    assert h.of_item("nothing known", {"finder": found(A)}) == ""


def test_failed_calls_and_odd_results_are_passed_over():
    assert h.entries({"tools_used": [{"result": {"ok": False, "items": [A]}}, {"result": "text"}, {"result": {"items": ["a", {"url": "u"}]}}]}) == []


def test_what_a_step_found_but_did_not_mention_goes_along_marked():
    from agentoodle.orchestration import handoff

    rows = [{"title": f"Thing number {n}", "url": f"https://x.example/{n}", "text": f"text of {n}"} for n in range(1, 4)]
    out = handoff.give({"a": {"output": "Found https://x.example/2", "tools_used": [{"name": "t", "result": {"ok": True, "items": rows}}]}}, None)["a"]["output"]
    said, unsaid = out.split("ALSO FOUND")
    assert "text of 2" in said and "text of 1" not in said
    assert "text of 1" in unsaid and "text of 3" in unsaid and "text of 2" not in unsaid
    finder = {"output": "Found https://x.example/2", "tools_used": [{"name": "t", "result": {"ok": True, "items": rows}}]}
    chosen = handoff.give({"a": finder, "b": {"output": "Best: https://x.example/3"}}, None)["a"]["output"]
    assert "ALSO FOUND" not in chosen                       # the choice has been made


def test_the_work_of_a_later_step_is_not_asked_for(monkeypatch):
    import asyncio

    from agentoodle.llm import judge
    from agentoodle.orchestration import tool_requests

    plan = {"agents": [{"key": "pick", "agent_id": "1", "name": "Picker", "description": "Picks", "depends_on": []},
                       {"key": "write", "agent_id": "2", "name": "Writer", "description": "Writes a file for each", "depends_on": ["pick"], "requested_tools": ["document_write"]},
                       {"key": "tell", "agent_id": "3", "name": "Teller", "description": "Tells", "depends_on": ["write"], "requested_tools": ["notify"]}]}
    answer: dict = {}

    async def ask(*a, **k):
        return answer
    monkeypatch.setattr(judge, "ask", ask)

    def later(who, tool):
        return asyncio.run(tool_requests.later_step(plan, who, tool, "to write the files"))
    answer = {"step0": True}
    assert later("1", "document_write")["key"] == "write"
    assert later("1", "notify")["key"] == "tell"           # not only the very next one
    assert later("3", "document_write") is None            # that step is behind it, not after it
    assert later("1", "web_fetch") is None                 # nobody after it has the tool
    answer = {"step0": False}
    assert later("1", "document_write") is None
    answer = None
    assert later("1", "document_write") is None            # no answer: a person is asked, as before


def test_a_saved_step_still_hands_over_its_entries_after_a_restart():
    import json

    from agentoodle.orchestration import handoff
    from agentoodle.orchestration.execution_manager import compact_for_checkpoint

    rows = [{"title": f"Job {i}", "url": f"https://jobs.test/{i}", "text": f"what job {i} asks for. " * 60} for i in range(12)]
    result = {"output": "I found Job 3 and more.", "tools_used": [{"name": "web_collect", "arguments": {}, "result": {"ok": True, "items": rows}}]}
    saved = json.loads(json.dumps(compact_for_checkpoint(result)))
    assert "https://jobs.test/11" in saved["tools_used"][0]["result"]                             # nothing of it is cut
    assert handoff.entries(saved) == rows
    assert handoff.entries(json.loads(json.dumps(compact_for_checkpoint(saved)))) == rows          # saved again after the restart
    given = handoff.give({"checker": saved}, None)["checker"]["output"]
    assert all(r["url"] in given for r in rows)
    assert "entries" not in compact_for_checkpoint({"output": "x", "tools_used": []})
