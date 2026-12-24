"""Who does what in a plan, whose results each agent needs, one run per item, and documents to send."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentoodle.orchestration.patterns import map_items
from agentoodle.planning import wiring
from agentoodle.planning.prompt_planner import PlannedAgent, PromptPlan, PromptPlanner


def agent(key, after=(), parent=None, role="specialist"):
    return PlannedAgent(key=key, name=key.title(), role=role, system_prompt="do the work well", depends_on=list(after), parent_key=parent)


def said(needs=(), does=()):
    return {"needs": list(needs), "does": list(does)}


def place(who, list_by, item="thing"):
    return {"words": "for each", "made": "one for each item", "who": who, "list_by": list_by, "item": item}


def test_a_forgotten_hand_off_and_the_run_per_item_are_put_in():
    team = [agent("finder"), agent("reader"), agent("chooser", ["finder"]), agent("writer", ["chooser"])]
    wiring.apply(team, {"chooser": said(["finder", "reader"]), "writer": said(["reader"]), "nobody": said(["finder"])}, [place("writer", "chooser", "chosen thing")])
    assert team[2].depends_on == ["finder", "reader"] and team[3].depends_on == ["chooser", "reader"]
    assert team[3].map == {"over": "chosen thing", "from": "chooser"} and team[2].map is None


def test_no_circle_is_made():
    team = [agent("aa", ["bb"]), agent("bb", ["cc"]), agent("cc")]
    wiring.apply(team, {"cc": said(["aa", "cc"]), }, [place("bb", "aa")])
    assert team[2].depends_on == [] and team[1].depends_on == ["cc"] and team[1].map is None


def test_the_leader_starts_last():
    team = [agent("lead", ["aa"], role="coordinator"), agent("aa", parent="lead"), agent("bb", ["aa"], parent="aa")]
    wiring.leader_waits_for_all(team)
    assert team[0].depends_on == ["aa", "bb"]


def test_tools_go_to_the_agent_that_uses_them():
    plan = PromptPlan(summary="s", agents=[agent("reader", role="analyst"), agent("finder", role="researcher"), agent("writer")])
    needs = {"web_search": True, "collect_many": True, "own_local_data": False, "save_output": True,
             "_said": {"finder": said(does=["web_search", "collect_many"]), "writer": said(does=["save_output"])}}
    PromptPlanner()._apply_tool_policy(plan, "x", {"web_collect", "web", "document_write"}, needs)
    tools = {a.key: a.requested_tools for a in plan.agents}
    assert "web_collect" in tools["finder"] and tools["reader"] == [] and tools["writer"] == ["document_write"]


def test_a_worker_with_helpers_under_it_keeps_its_tools():
    plan = PromptPlan(summary="s", agents=[agent("lead", role="coordinator"), agent("finder", parent="lead", role="researcher"), agent("reader", parent="lead"),
                                           agent("writer", parent="finder")])
    needs = {"web_search": True, "collect_many": True, "_said": {"finder": said(does=["web_search", "collect_many"])}}
    PromptPlanner()._apply_tool_policy(plan, "x", {"web_collect", "web"}, needs)
    assert "web_collect" in plan.agents[1].requested_tools and plan.agents[2].requested_tools == []


def test_a_run_per_item_wins_over_a_self_review():
    team = [agent("chooser"), agent("writer", ["chooser"])]
    team[1].refine = {"until": "good", "reviewer": "writer", "max_rounds": 3}
    wiring.apply(team, {}, [place("writer", "chooser")])
    assert team[1].map and team[1].refine is None


def test_the_narrowed_list_is_used_and_the_reporter_gathers():
    team = [agent("finder"), agent("chooser", ["finder"]), agent("writer", ["chooser"]), agent("teller", ["writer"], role="reporter")]
    wiring.apply(team, {}, [place("writer", "finder"), place("teller", "chooser")])
    assert team[2].map["from"] == "chooser" and team[3].map is None


def test_one_agent_named_twice_still_gets_its_run_per_item():
    team = [agent("chooser"), agent("writer", ["chooser"], role="reporter")]
    wiring.apply(team, {}, [place("writer", "chooser"), place("writer", "chooser")])
    assert team[1].map


def test_a_second_leader_in_front_of_everybody_is_taken_out():
    team = [agent("job_leader", role="coordinator"), agent("boss", parent="job_leader"), agent("aa", ["boss"], "job_leader"), agent("bb", ["aa"], "boss"), agent("cc", ["bb"], "job_leader")]
    gone = wiring.second_leader(team, {"boss": said(["aa", "bb", "cc"])})
    assert gone.key == "boss" and wiring.second_leader(team, {"boss": said(["aa"]), "cc": said(["boss", "aa", "bb"])}) is None
    wiring.take_out(team, gone)
    assert [a.key for a in team] == ["job_leader", "aa", "bb", "cc"] and team[1].depends_on == [] and team[2].parent_key == "job_leader"


def test_a_leader_behind_the_one_that_finishes_the_work_is_left_out():
    team = [agent("lead", ["finder", "maker", "teller"], role="coordinator"), agent("finder", parent="lead"), agent("maker", ["finder"], "lead"), agent("teller", ["maker"], "lead", "reporter")]
    assert wiring.last_one_leads(team).key == "lead"
    assert [(a.key, a.parent_key) for a in team] == [("finder", "teller"), ("maker", "teller"), ("teller", None)]
    ends = [agent("lead", ["aa", "bb"], role="coordinator"), agent("aa", parent="lead"), agent("bb", parent="lead")]
    assert wiring.last_one_leads(ends) is None and len(ends) == 3                      # two ends: somebody has to bring them together
    many = [agent("lead", ["aa", "bb"], role="coordinator"), agent("aa", parent="lead"), agent("bb", ["aa"], "lead")]
    many[2].map = {"over": "thing", "from": "aa"}
    assert wiring.last_one_leads(many) is None


def test_only_words_of_the_request_count():
    team, places = [agent("aa"), agent("bb")], [{**place("bb", "aa"), "words": "For each found job, a letter"}, {**place("aa", "bb"), "words": "for every page"},
                                               {**place("bb", "aa"), "words": "a letter", "made": "one for all items together"}]
    out = asyncio.run(wiring.separate(Client({"places": places}), "m", "Find jobs. For each found job: a letter.", team))
    assert [p["who"] for p in out] == ["bb"]


class Client:
    def __init__(self, content):
        self.content = content

    async def chat(self, *a, **k):
        if isinstance(self.content, Exception):
            raise self.content
        return {"content": json.dumps(self.content)}


def test_items_are_copied_from_the_result_and_have_to_agree_with_their_count():
    spec, node = {"over": "chosen_things", "from": "a", "max_items": None}, {"name": "n"}
    text = "I chose two.\n\n\n1. **Red ball**\n   Link: https://x.test/1\n2. **Blue ball**\n   Link: https://x.test/2\n\nNot chosen: green ball"

    class Counts(Client):
        asked = 0

        async def chat(self, messages, **k):
            Counts.asked += 1
            rows = [{"name": "Red ball", "first": 2, "last": 3}, {"name": "Blue ball", "first": 4, "last": 5}]
            assert "4: 2. **Blue ball**" in messages[1]["content"]
            return {"content": json.dumps({"thing": "a ball", "how_many": 2, "items": rows[:Counts.asked]})}
    items = asyncio.run(map_items(node, spec, {"a": text}, "goal", Counts(None)))
    assert Counts.asked == 2 and items == ["1. **Red ball**\n   Link: https://x.test/1", "2. **Blue ball**\n   Link: https://x.test/2"]


def test_an_empty_list_is_an_answer_and_an_unreadable_one_is_not():
    spec, node = {"over": "things", "from": None, "max_items": None}, {"name": "n"}
    assert asyncio.run(map_items(node, spec, {"a": "nothing found"}, "goal", Client({"thing": "x", "how_many": 0, "items": []}))) == []
    assert asyncio.run(map_items(node, spec, {"a": "x"}, "goal", Client(RuntimeError("down")))) is None


@pytest.fixture
def saved(monkeypatch, tmp_path):
    from agentoodle.tools import documents
    from agentoodle.tools.gateway import tool_gateway

    monkeypatch.setattr(tool_gateway, "workspace", tmp_path)

    async def write(kind, text, target, max_pages=0):
        if "FAIL" in text:
            raise RuntimeError("no renderer")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"{kind}:{text}".encode())
        return {"pages": 2} if kind == "pdf" else {}

    monkeypatch.setattr(documents, "write", write)
    return SimpleNamespace(call=lambda **a: asyncio.run(tool_gateway._document_write(a)), folder=tmp_path)


def test_a_document_to_send_is_a_pdf(saved):
    out = saved.call(title="My letter", markdown="# Me\ntext", format="pdf", max_pages=1)
    assert out["ok"] and out["path"] == "outputs/My_letter.pdf" and out["document"]["format"] == "pdf" and "Shorten" in out["note"]
    assert (saved.folder / "outputs/My_letter.pdf").read_bytes().startswith(b"pdf:# Me")
    with pytest.raises(FileExistsError):
        saved.call(title="My letter", markdown="other", format="pdf")
    with pytest.raises(RuntimeError):
        saved.call(title="My letter", markdown="FAIL", format="pdf", overwrite=True)
    assert [f.name for f in (saved.folder / "outputs").iterdir()] == ["My_letter.pdf"]         # the old one is still whole, no leftovers
    assert saved.call(title="Plan", markdown="x", path="outputs/plan.docx")["document"]["format"] == "docx"
    assert saved.call(title="Note", markdown="x")["path"] == "outputs/Note.md"


def test_every_agent_gets_the_persons_words_as_background_of_its_part():
    from agentoodle.orchestration.engine import _own_part, _whole_request

    long = "Make it for me. " + "x" * 3000 + " Never write in red."
    told = _whole_request(long)
    assert long in told and told.startswith("BACKGROUND") and "not your task" in told
    assert _own_part(told + "\n\nYour specific responsibility: Read the notes") == "Read the notes"
    assert _whole_request("Do it", alone=True) == "The person's request:\nDo it"
    huge = _whole_request("Start wish. " + "y" * 50000 + " End wish.")
    assert "Start wish." in huge and "End wish." in huge and len(huge) < 13000


def test_what_is_taken_for_granted_reaches_the_agent_and_the_review():
    from types import SimpleNamespace as N

    from agentoodle.orchestration.engine import _GRANTED, _own_part, _taken_for_granted

    class Client:
        async def chat(self, messages, **_):
            if "complaints" in str(_.get("response_format")):
                return {"content": json.dumps({"complaints": [{"so_it_must": "Nothing gets lost", "who": ["reader", "stranger"]}, {"so_it_must": "Said it", "who": ["writer"]}, {"so_it_must": " "}]})}
            return {"content": json.dumps({"t0": "granted", "t1": "said"})}
    agents = [N(key="reader", name="Reader", description="Reads"), N(key="writer", name="Writer", description="Writes")]
    assert asyncio.run(wiring.expected(Client(), "m", "Do it", agents)) == {"reader": ["Nothing gets lost"], "writer": []}
    told = "BACKGROUND\n\n" + _GRANTED + "- Nothing gets lost\n- Each differs\n\n\nYour specific responsibility: Read"
    assert _taken_for_granted(told) == ["Nothing gets lost", "Each differs"] and _own_part(told) == "Read"
    assert _taken_for_granted("Your specific responsibility: Read") == []


def test_a_run_for_one_item_is_judged_by_that_item():
    from agentoodle.orchestration.engine import _own_part

    part = _own_part("BACKGROUND\n\n\nYour specific responsibility: Write a letter for each firm.\n\nYour item (2 of 3; do this one only): Mill Ltd, https://m.test\n\nTHE ENTRIES THEMSELVES: other things")
    assert part.startswith("Write a letter for each firm.") and "2 of 3; do this one only): Mill Ltd" in part and "other runs" in part and "ENTRIES" not in part
    assert _own_part("Your specific responsibility: Read it\n\nmore") == "Read it"
